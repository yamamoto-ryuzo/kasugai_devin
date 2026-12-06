"""Command line interface for the KASUGAI Devin core task flow."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from .completion_check import completion_report, merged_completion_summary
from .config import db_path, handoff_path, load_config, state_dir
from .devin_hooks import (
    capture_user_prompt,
    compact_print,
    end_session_runs,
    install_hooks,
    install_user_hooks,
    read_hook_payload,
    stop_hook_result,
)
from .github_sync import report_completed_result, sync_repo
from .handoff import write_handoff
from .models import Task, lineage_metadata, lineage_root_id, utcnow
from .rate_limit import extract_wait_seconds
from .results_io import append_task_to_results, import_results, results_task_id
from .runner import QueueLock, git_dirty, prepare_prompt, write_notifications_file
from .scheduler import eligible_tasks, next_task, queue_summary
from .store import TaskStore
from .worker_session import launch_task_worker


def open_store(cfg):
    return TaskStore(db_path(cfg))


def print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def task_json(task):
    if task is None:
        return None
    lineage = lineage_metadata(task)
    return {
        "id": task.id,
        "parent_task_id": lineage["parent_id"],
        "root_task_id": lineage["root_id"],
        "lineage_depth": lineage["depth"],
        "title": task.title,
        "repo": task.repo,
        "origin": task.origin,
        "severity": task.severity,
        "state": task.state,
        "priority": task.priority,
        "attempts": task.attempts,
        "max_attempts": task.max_attempts,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "source_ref": task.source_ref,
        "defer_until": task.defer_until,
        "user_note": task.user_note,
        "last_error": task.last_error,
    }


def cmd_init_config(args, cfg):
    example = Path(__file__).resolve().parents[1] / "config" / "config.example.json"
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not args.force:
        raise SystemExit(f"既に存在します: {target}")
    target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    print_json({"created": str(target)})


def _resolve_scope_root(store, ref: str) -> str:
    try:
        return store.resolve_lineage_root_id(ref)
    except KeyError:
        raise SystemExit(f"parent/scope task_id が見つかりません: {ref}")


def cmd_add(args, cfg):
    store = open_store(cfg)
    try:
        repo = store.register_repository(str(Path(args.repo).resolve()))
        import_results(store, Path(repo) / ".devin" / "RESULTS.md", repo)
        task = Task(
            id=results_task_id(repo, args.title),
            title=args.title,
            repo=repo,
            description=args.description or "",
            origin=args.origin,
            severity=args.severity,
            state="inbox" if args.inbox else "ready",
            priority=args.priority,
            verification=args.verification or "",
            acceptance=args.acceptance or "",
            source_ref=args.source or f"{repo}/.devin/RESULTS.md: {args.title}",
            max_attempts=args.max_attempts,
            metadata={"urgent": args.urgent},
        )
        parent_ref = getattr(args, "parent_task_id", "")
        if parent_ref:
            store.attach_child_lineage(task, parent_ref)
        existing = store.get(task.id)
        if existing:
            if parent_ref:
                existing = store.attach_existing_child(existing.id, parent_ref)
                write_handoff(store, handoff_path(cfg), reason=f"attach-existing:{existing.id}")
            print_json({"existing": task_json(existing)})
            return
        append_task_to_results(task)
        added = store.upsert_task(task)
        write_handoff(store, handoff_path(cfg), reason="cli-add")
        print_json({"added": task_json(added)})
    finally:
        store.close()


def cmd_attach_task(args, cfg):
    store = open_store(cfg)
    try:
        try:
            task = store.attach_existing_child(args.task_id, args.parent_task_id)
        except (KeyError, ValueError) as exc:
            raise SystemExit(str(exc))
        write_handoff(store, handoff_path(cfg), reason=f"attach-task:{args.task_id}")
        print_json({"attached": task_json(task)})
    finally:
        store.close()


def cmd_lineage(args, cfg):
    store = open_store(cfg)
    try:
        try:
            root_id = store.resolve_lineage_root_id(args.task_id)
        except KeyError:
            raise SystemExit(f"task_id が見つかりません: {args.task_id}")
        members = sorted(store.lineage_members(root_id), key=lambda task: (task.created_at, task.id))
        print_json({
            "root_task_id": root_id,
            "incomplete_children": [task_json(task) for task in store.incomplete_lineage_children(root_id)],
            "members": [task_json(task) for task in members],
        })
    finally:
        store.close()


def cmd_list(args, cfg):
    store = open_store(cfg)
    try:
        states = args.states.split(",") if args.states else None
        tasks = sorted(store.list_tasks(states=states, repo=args.repo), key=lambda task: (task.state, task.created_at))
        if args.json:
            print_json([task_json(task) for task in tasks])
        else:
            for task in tasks:
                print(f"{task.id}\t{task.state}\t{task.origin}/{task.severity}\t{task.repo}\t{task.title}")
    finally:
        store.close()


def cmd_status(args, cfg):
    store = open_store(cfg)
    try:
        print_json({
            "task_ssot": "各対象リポジトリの .devin/RESULTS.md",
            "repository_registry": str(db_path(cfg)),
            "summary": queue_summary(store),
            "next": task_json(next_task(store)),
            "active_runs": [dict(row) for row in store.active_runs()],
            "unread_notifications": len(store.unread_notifications()),
        })
    finally:
        store.close()


def cmd_next(args, cfg):
    store = open_store(cfg)
    try:
        scope = _resolve_scope_root(store, args.parent_task_id) if getattr(args, "parent_task_id", "") else ""
        print_json({
            "scope_root_id": scope,
            "next": task_json(next_task(store, root_id=scope)),
            "eligible": [task_json(task) for task in eligible_tasks(store, root_id=scope)[:10]],
        })
    finally:
        store.close()


def cmd_import_results(args, cfg):
    store = open_store(cfg)
    try:
        imported = import_results(store, args.path, str(Path(args.repo).resolve()))
        write_handoff(store, handoff_path(cfg), reason="import-results")
        print_json({"imported": [task_json(task) for task in imported], "count": len(imported)})
    finally:
        store.close()


def cmd_sync_github(args, cfg):
    store = open_store(cfg)
    try:
        repos = cfg.get("repos", {})
        targets = []
        if args.repo:
            wanted = str(Path(args.repo).resolve()).replace("\\", "/").rstrip("/").lower()
            local_path = next(
                (
                    local for local in repos
                    if str(Path(local).resolve()).replace("\\", "/").rstrip("/").lower() == wanted
                ),
                None,
            )
            info = repos.get(local_path) if local_path else None
            if not info:
                raise SystemExit(f"config repos に {args.repo} がありません")
            targets.append((local_path, info["github"]))
        else:
            targets = [(local, info["github"]) for local, info in repos.items() if info.get("github")]
        imported = []
        for local, github_repo in targets:
            imported.extend(sync_repo(store, github_repo=github_repo, local_repo=str(Path(local).resolve())))
        write_handoff(store, handoff_path(cfg), reason="sync-github")
        print_json({"imported": [task_json(task) for task in imported], "count": len(imported)})
    finally:
        store.close()


def cmd_report_github_result(args, cfg):
    store = open_store(cfg)
    try:
        task = store.get(args.task_id)
        if not task:
            raise SystemExit(f"task_id が見つかりません: {args.task_id}")
        repos = cfg.get("repos", {})
        local = next(
            (
                path for path in repos
                if str(Path(path).resolve()).replace("\\", "/").rstrip("/").lower()
                == str(Path(task.repo).resolve()).replace("\\", "/").rstrip("/").lower()
            ),
            None,
        )
        mapped_repo = repos.get(local, {}).get("github", "") if local else ""
        if not mapped_repo or mapped_repo.casefold() != task.github_repo.casefold():
            raise SystemExit("対象 repo の GitHub mapping が config にないか、Issue の repository と一致しません")
        print_json(report_completed_result(store, args.task_id))
    finally:
        store.close()


def _worker_session_id_from_journal(cfg, run_id: str) -> str:
    path = state_dir(cfg) / "runs" / "journal" / f"{run_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("session_id") or "")


def _wait_for_worker_session_binding(cfg, run_id: str, timeout_sec: float) -> str:
    deadline = time.time() + max(0.0, timeout_sec)
    while True:
        session_id = _worker_session_id_from_journal(cfg, run_id)
        if session_id:
            return session_id
        if time.time() >= deadline:
            return ""
        time.sleep(0.5)


def _requeue_after_worker_launch_failure(store, cfg, task_id: str, run_id: str, exc: Exception) -> dict:
    message = f"worker session launch failed: {exc}"
    store.finish_run(run_id, "interrupted", error=message)
    task = store.get(task_id)
    if task and task.attempts < task.max_attempts:
        store.set_state(task_id, "ready", error=message)
        state = "ready"
    else:
        store.set_state(task_id, "blocked", error=message)
        state = "blocked"
    write_handoff(store, handoff_path(cfg), reason=f"worker-launch-failed:{task_id}")
    return {"state": state, "error": message}


def _launch_claimed_worker(store, cfg, task, run_id: str, prompt: Path, *, verify_timeout_sec: float) -> dict:
    try:
        command = launch_task_worker(cfg, prompt, task)
    except (OSError, FileNotFoundError) as exc:
        failure = _requeue_after_worker_launch_failure(store, cfg, task.id, run_id, exc)
        return {"status": "launch-failed", **failure}
    write_handoff(store, handoff_path(cfg), reason=f"worker-launched:{task.id}:{run_id}")
    session_id = _wait_for_worker_session_binding(cfg, run_id, verify_timeout_sec)
    result = {
        "status": "launched",
        "launch_command": command,
        "worker_binding": "bound" if session_id else "unverified",
    }
    if session_id:
        result["worker_session_id"] = session_id
    else:
        result["warning"] = (
            "worker session の起動は発行しましたが、hook による session/run 結合を確認できませんでした。"
            "run は継続扱いです。install-user-hooks / install-hooks の設定と heartbeat を確認してください"
        )
    return result


def _claim_task(store, cfg, task, *, launch_worker: bool, launch_timeout: float) -> dict:
    write_handoff(store, handoff_path(cfg), reason="before-claim")
    run_id = store.start_run(task.id)
    run_dir, prompt, handoff = prepare_prompt(
        task,
        cfg,
        conversation=store.task_conversation(task.id),
        run_id=run_id,
    )
    store.update_run(
        run_id,
        prompt_path=str(prompt),
        handoff_path=str(handoff),
        result_path=str(run_dir / "result.json"),
    )
    result = {
        "status": "claimed",
        "run_id": run_id,
        "task": task_json(task),
        "prompt": str(prompt),
        "handoff": str(handoff),
        "result_json": str(run_dir / "result.json"),
        "result_md": str(run_dir / "result.md"),
    }
    if launch_worker:
        result.update(_launch_claimed_worker(store, cfg, task, run_id, prompt, verify_timeout_sec=launch_timeout))
        result["worker_session"] = "dedicated-one-task"
    return result


def cmd_claim_next(args, cfg):
    """Atomically claim the next task, optionally in a dedicated worker session."""
    lock = QueueLock(state_dir(cfg) / "orchestrator.lock")
    with lock:
        store = open_store(cfg)
        try:
            if store.active_runs() or store.list_tasks(states=["running"]):
                print_json({"status": "busy", "message": "別の課題を実行中です"})
                return
            scope = _resolve_scope_root(store, args.parent_task_id) if getattr(args, "parent_task_id", "") else ""
            task = next_task(store, root_id=scope)
            if not task:
                print_json({"status": "empty", "scope_root_id": scope})
                return
            try:
                result = _claim_task(
                    store,
                    cfg,
                    task,
                    launch_worker=args.launch_worker,
                    launch_timeout=args.launch_timeout,
                )
            except RuntimeError as exc:
                print_json({"status": "busy", "message": str(exc), "scope_root_id": scope})
                return
            result["scope_root_id"] = scope or lineage_root_id(task)
            print_json(result)
        finally:
            store.close()


def cmd_resume_task(args, cfg):
    """Resume one needs_user/ready task and optionally launch a fresh worker session."""
    lock = QueueLock(state_dir(cfg) / "orchestrator.lock")
    with lock:
        store = open_store(cfg)
        try:
            if store.active_runs() or store.list_tasks(states=["running"]):
                print_json({"status": "busy", "message": "別の課題を実行中です"})
                return
            task = store.get(args.task_id)
            if not task:
                print_json({"status": "missing", "task_id": args.task_id})
                return
            if task.state == "needs_user":
                try:
                    store.set_state(task.id, "ready", user_note=args.note or "")
                except (RuntimeError, ValueError) as exc:
                    print_json({"status": "user-reply-required", "task_id": task.id, "error": str(exc)})
                    return
                task = store.get(task.id) or task
            if task.state != "ready":
                print_json({"status": f"not-resumable-{task.state}", "task_id": task.id})
                return
            hook = task.metadata.get("_devin_hook", {})
            stored_session_id = str(hook.get("session_id", "")) if isinstance(hook, dict) else ""
            session_id = "" if args.launch_worker else stored_session_id
            try:
                run_id = store.start_run(task.id, session_id=session_id)
            except RuntimeError as exc:
                print_json({"status": "busy", "message": str(exc)})
                return
            run_dir, prompt, handoff = prepare_prompt(
                task,
                cfg,
                conversation=store.task_conversation(task.id),
                run_id=run_id,
            )
            store.update_run(
                run_id,
                prompt_path=str(prompt),
                handoff_path=str(handoff),
                result_path=str(run_dir / "result.json"),
            )
            write_handoff(store, handoff_path(cfg), reason=f"resume-task:{task.id}:{run_id}")
            result = {
                "status": "resumed",
                "run_id": run_id,
                "task": task_json(store.get(task.id) or task),
                "prompt": str(prompt),
                "handoff": str(handoff),
                "result_json": str(run_dir / "result.json"),
                "result_md": str(run_dir / "result.md"),
                "message": "この run_id だけを使って課題を再開し、停止前に finish-run で閉じてください",
            }
            if args.launch_worker:
                result.update(_launch_claimed_worker(store, cfg, task, run_id, prompt, verify_timeout_sec=args.launch_timeout))
                result["worker_session"] = "dedicated-one-task"
            print_json(result)
        finally:
            store.close()


def cmd_completion_check(args, cfg):
    store = open_store(cfg)
    try:
        row = store.find_run(args.run_id)
        if not row:
            raise SystemExit(f"run_id が見つかりません: {args.run_id}")
        report = completion_report(row)
        print_json(report)
        if report["status"] == "failed":
            raise SystemExit(1)
    finally:
        store.close()


def cmd_finish_run(args, cfg):
    store = open_store(cfg)
    try:
        row = store.find_run(args.run_id)
        if not row:
            raise SystemExit(f"run_id が見つかりません: {args.run_id}")
        task_id = row["task_id"]
        retry_defer = {}
        summary = args.summary or ""
        if args.status == "completed":
            completion = completion_report(row)
            if completion["status"] == "failed":
                issues = "; ".join(completion["issues"])
                raise SystemExit(
                    "完了検証が不足しているため completed にできません。"
                    f"{issues}。result JSON を修正してから再実行してください。"
                )
            summary = merged_completion_summary(summary, completion)
        store.finish_run(args.run_id, args.status, summary=summary, error=args.error or "")
        completed_task_state = ""
        if args.status == "completed":
            completed_task_state = store.complete_lineage_task(task_id, summary=summary)
        elif args.status == "needs_user":
            note = args.note or args.summary or "ユーザー判断が必要です"
            store.set_state(task_id, "needs_user", user_note=note)
            store.notify(f"{task_id}: {note}", task_id=task_id, level="needs_user")
            write_notifications_file(store, cfg)
        elif args.status in {"failed", "interrupted", "stalled"}:
            task = store.get(task_id)
            message = args.error or args.summary or args.status
            retry_wait = args.retry_after_seconds
            if retry_wait is None:
                retry_wait = extract_wait_seconds(message)
            if task and task.attempts < task.max_attempts and retry_wait is not None:
                scheduled = store.schedule_rate_limit_retry(
                    task_id,
                    wait_seconds=retry_wait,
                    error=message,
                    buffer_seconds=int(cfg.get("rateLimitBufferSec", 600)),
                )
                retry_defer = {
                    "defer_until": scheduled.defer_until,
                    "retry_wait_seconds": retry_wait,
                    "retry_buffer_seconds": int(cfg.get("rateLimitBufferSec", 600)),
                }
            elif task and task.attempts < task.max_attempts and args.retry:
                store.set_state(task_id, "ready", error=message)
            else:
                store.set_state(task_id, "blocked", error=message)
        write_handoff(store, handoff_path(cfg), reason=f"finish-run:{args.run_id}")
        result = {"finished": args.run_id, "task_id": task_id, "status": args.status}
        if completed_task_state:
            result["task_state"] = completed_task_state
            result["scope_root_id"] = lineage_root_id(store.get(task_id)) if store.get(task_id) else ""
        result.update(retry_defer)
        print_json(result)
    finally:
        store.close()


def cmd_heartbeat(args, cfg):
    store = open_store(cfg)
    try:
        if args.run_id:
            run_id = args.run_id
        else:
            row = store.run_for_task(args.task_id)
            if not row:
                raise SystemExit(f"実行中のrunがありません: {args.task_id}")
            run_id = row["run_id"]
        store.heartbeat(run_id)
        write_handoff(store, handoff_path(cfg), reason=f"heartbeat:{run_id}")
        print_json({"heartbeat": run_id, "at": utcnow()})
    finally:
        store.close()


def cmd_set_state(args, cfg):
    store = open_store(cfg)
    try:
        store.set_state(args.task_id, args.state, error=args.error or "", user_note=args.note or "")
        if args.state == "needs_user":
            store.notify(f"{args.task_id}: {args.note or 'ユーザー判断が必要です'}", task_id=args.task_id, level="needs_user")
            write_notifications_file(store, cfg)
        write_handoff(store, handoff_path(cfg), reason=f"state:{args.task_id}:{args.state}")
        print_json({"updated": args.task_id, "state": args.state})
    finally:
        store.close()


def cmd_handoff(args, cfg):
    store = open_store(cfg)
    try:
        path = write_handoff(store, args.output or handoff_path(cfg), reason=args.reason)
        print_json({"handoff": str(path)})
    finally:
        store.close()


def cmd_notifications(args, cfg):
    store = open_store(cfg)
    try:
        path = write_notifications_file(store, cfg)
        rows = [dict(row) for row in store.unread_notifications()]
        if args.mark_all_read:
            for row in rows:
                store.mark_notification_read(row["id"])
        print_json({"path": str(path), "unread": rows})
    finally:
        store.close()


def cmd_watch(args, cfg, *, quiet=False):
    """One watchdog pass: flag stale active runs and regenerate handoff."""
    store = open_store(cfg)
    try:
        timeout = int(cfg.get("heartbeatTimeoutSec", 1200))
        now = time.time()
        stale = []
        for row in store.active_runs():
            try:
                from datetime import datetime
                heartbeat = datetime.fromisoformat(row["heartbeat_at"].replace("Z", "+00:00"))
                age = now - heartbeat.timestamp()
            except Exception:
                age = timeout + 1
            if age <= timeout:
                continue
            stale.append(dict(row))
            store.update_run(row["run_id"], status="stalled", error="heartbeat timeout")
            task = store.get(row["task_id"])
            if task and task.state == "running":
                dirty = git_dirty(task.repo)
                if dirty:
                    store.set_state(task.id, "blocked", error="watchdog: 中断前の未コミット変更あり。差分を確認して手動再開してください")
                    store.notify(
                        f"{task.id}: 中断前の未コミット変更を検出しました。差分確認後に再開してください",
                        task_id=task.id,
                        level="warning",
                    )
                elif task.attempts >= task.max_attempts:
                    store.set_state(task.id, "blocked", error="watchdog: heartbeat timeout")
                else:
                    store.set_state(task.id, "ready", error="watchdog: interrupted; resume from handoff")
            store.notify(
                f"{row['task_id']}: 実行が停止した可能性があります。引き継ぎMDから再開してください",
                task_id=row["task_id"],
                level="warning",
            )
        write_notifications_file(store, cfg)
        path = write_handoff(store, handoff_path(cfg), reason="watchdog")
        if not quiet or stale:
            print_json({"stale": stale, "handoff": str(path)})
    finally:
        store.close()


def cmd_watch_loop(args, cfg):
    """Long-running watchdog only; it never starts task execution."""
    interval = max(30, args.interval)
    print(f"watchdog start: interval={interval}s; stop with Ctrl+C", flush=True)
    while True:
        try:
            cmd_watch(args, cfg, quiet=True)
        except Exception as exc:
            print_json({"watchdog_error": str(exc), "at": utcnow()})
        time.sleep(interval)


def cmd_hook_user_prompt(args, cfg):
    payload = read_hook_payload()
    store = open_store(cfg)
    try:
        compact_print(capture_user_prompt(store, cfg, payload))
    finally:
        store.close()


def cmd_hook_stop(args, cfg):
    payload = read_hook_payload()
    store = open_store(cfg)
    try:
        compact_print(stop_hook_result(store, cfg, payload))
    finally:
        store.close()


def cmd_hook_session_end(args, cfg):
    payload = read_hook_payload()
    store = open_store(cfg)
    try:
        compact_print(end_session_runs(store, cfg, payload))
    finally:
        store.close()


def cmd_install_hooks(args, cfg):
    _ = cfg
    print_json(install_hooks(args.repo))


def cmd_install_user_hooks(args, cfg):
    _ = (args, cfg)
    print_json(install_user_hooks())


def build_parser():
    parser = argparse.ArgumentParser(prog="task_queue", description="KASUGAI Devin core task flow")
    parser.add_argument("--config", help="config JSON path")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init-config")
    s.add_argument("output")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_init_config)

    s = sub.add_parser("add")
    s.add_argument("title")
    s.add_argument("--repo", required=True)
    s.add_argument("--description", default="")
    s.add_argument("--origin", choices=["user", "verification", "system"], default="user")
    s.add_argument("--severity", choices=["none", "blocker", "critical", "major", "minor"], default="none")
    s.add_argument("--priority", type=int, default=0)
    s.add_argument("--verification", default="")
    s.add_argument("--acceptance", default="")
    s.add_argument("--source", default="manual-cli")
    s.add_argument("--max-attempts", type=int, default=2)
    s.add_argument("--urgent", action="store_true")
    s.add_argument("--inbox", action="store_true", help="実行候補にせず inbox として保存")
    s.add_argument(
        "--parent-task-id", "--parent",
        dest="parent_task_id",
        default="",
        help="親課題またはその lineage 内課題の id。子課題はルート親へ平たく接続",
    )
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("attach-task", help="既存課題を親課題 lineage の子課題として接続")
    s.add_argument("task_id")
    s.add_argument("--parent-task-id", "--parent", dest="parent_task_id", required=True)
    s.set_defaults(func=cmd_attach_task)

    s = sub.add_parser("lineage", help="親課題 scope のメンバーと未完了一覧を表示")
    s.add_argument("task_id")
    s.set_defaults(func=cmd_lineage)

    s = sub.add_parser("list")
    s.add_argument("--states", default="")
    s.add_argument("--repo", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    sub.add_parser("status").set_defaults(func=cmd_status)
    s = sub.add_parser("next")
    s.add_argument("--parent-task-id", "--parent", dest="parent_task_id", default="", help="指定した親課題 scope だけを対象にする")
    s.set_defaults(func=cmd_next)

    s = sub.add_parser("import-results")
    s.add_argument("path")
    s.add_argument("--repo", required=True)
    s.set_defaults(func=cmd_import_results)

    sub.add_parser("hook-user-prompt", help=argparse.SUPPRESS).set_defaults(func=cmd_hook_user_prompt)
    sub.add_parser("hook-stop", help=argparse.SUPPRESS).set_defaults(func=cmd_hook_stop)
    sub.add_parser("hook-session-end", help=argparse.SUPPRESS).set_defaults(func=cmd_hook_session_end)

    s = sub.add_parser("install-hooks", help="Devin lifecycle hook を repo の .devin/hooks.v1.json に登録")
    s.add_argument("repo")
    s.set_defaults(func=cmd_install_hooks)
    sub.add_parser("install-user-hooks", help="Devin lifecycle hook をユーザー設定へ登録し全 repo で有効化").set_defaults(func=cmd_install_user_hooks)

    s = sub.add_parser("sync-github")
    s.add_argument("--repo", default="")
    s.set_defaults(func=cmd_sync_github)

    s = sub.add_parser("report-github-result", help="完了した課題の詳細な結果を GitHub Issue へコメント")
    s.add_argument("task_id")
    s.set_defaults(func=cmd_report_github_result)

    s = sub.add_parser("claim-next", help="次の課題を原子的に確保")
    s.add_argument("--parent-task-id", "--parent", dest="parent_task_id", default="", help="指定した親課題 scope 内だけから次の課題を確保")
    s.add_argument("--launch-worker", action="store_true", help="確保した1課題だけを処理する専用 Devin セッションを起動")
    s.add_argument("--launch-timeout", type=float, default=15.0, help="worker session/run 結合を確認する秒数")
    s.set_defaults(func=cmd_claim_next)

    s = sub.add_parser("resume-task", help="needs_user/ready の1課題を再開し、必要時は専用 Devin セッションを起動")
    s.add_argument("task_id")
    s.add_argument("--note", default="", help="needs_user から再開するときのユーザー返信メモ")
    s.add_argument("--launch-worker", action="store_true", help="再開用の1課題専用 Devin セッションを起動")
    s.add_argument("--launch-timeout", type=float, default=15.0, help="worker session/run 結合を確認する秒数")
    s.set_defaults(func=cmd_resume_task)

    s = sub.add_parser("completion-check", help="worker result JSON の完了検証 evidence を確認")
    s.add_argument("run_id")
    s.set_defaults(func=cmd_completion_check)

    s = sub.add_parser("finish-run", help="claim-next/resume-task/lifecycle hook で確保した実行を完了処理")
    s.add_argument("run_id")
    s.add_argument("--status", choices=["completed", "failed", "needs_user", "interrupted", "stalled"], required=True)
    s.add_argument("--summary", default="")
    s.add_argument("--error", default="")
    s.add_argument("--note", default="")
    s.add_argument("--retry", action="store_true", help="失敗時に max_attempts 内なら ready へ戻す")
    s.add_argument(
        "--retry-after-seconds",
        "--provider-wait-seconds",
        dest="retry_after_seconds",
        type=int,
        default=None,
        help="提供者が指定した待機秒数。rate limit 時は rateLimitBufferSec を加算",
    )
    s.set_defaults(func=cmd_finish_run)

    s = sub.add_parser("heartbeat", help="実行中課題の稼働と引き継ぎMDを更新")
    target = s.add_mutually_exclusive_group(required=True)
    target.add_argument("--run-id", default="")
    target.add_argument("--task-id", default="")
    s.set_defaults(func=cmd_heartbeat)

    for name, state in [
        ("done", "done"),
        ("block", "blocked"),
        ("needs-user", "needs_user"),
        ("ready", "ready"),
        ("defer", "deferred"),
        ("cancel", "cancelled"),
    ]:
        s = sub.add_parser(name)
        s.add_argument("task_id")
        s.add_argument("--error", default="")
        s.add_argument("--note", default="")
        s.set_defaults(func=cmd_set_state, state=state)

    s = sub.add_parser("handoff")
    s.add_argument("--output", default="")
    s.add_argument("--reason", default="manual")
    s.set_defaults(func=cmd_handoff)

    s = sub.add_parser("notifications")
    s.add_argument("--mark-all-read", action="store_true")
    s.set_defaults(func=cmd_notifications)

    sub.add_parser("watch").set_defaults(func=cmd_watch)
    s = sub.add_parser("watch-loop", help="実行を開始しない常駐監視")
    s.add_argument("--interval", type=int, default=60)
    s.set_defaults(func=cmd_watch_loop)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    args.func(args, cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
