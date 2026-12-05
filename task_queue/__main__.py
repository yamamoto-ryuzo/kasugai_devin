"""Command line interface for the KASUGAI Devin orchestration system."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

from .config import db_path, handoff_path, load_config, state_dir
from .github_sync import report_completed_result, sync_repo
from .handoff import write_handoff
from .results_io import append_task_to_results, import_results, results_task_id
from .runner import QueueLock, run_next_once, write_notifications_file
from .scheduler import eligible_tasks, next_task, queue_summary, rate_limit_resume_candidate
from .store import TaskStore
from .models import Task, utcnow
from .rate_limit import extract_wait_seconds
from .devin_hooks import (
    capture_user_prompt,
    compact_print,
    end_session_runs,
    install_hooks,
    install_user_hooks,
    read_hook_payload,
    stop_hook_result,
)


def open_store(cfg):
    return TaskStore(db_path(cfg))


def print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def task_json(t):
    if t is None:
        return None
    return {
        "id": t.id, "title": t.title, "repo": t.repo, "origin": t.origin,
        "severity": t.severity, "state": t.state, "priority": t.priority,
        "execution_mode": t.execution_mode, "attempts": t.attempts,
        "max_attempts": t.max_attempts, "created_at": t.created_at,
        "updated_at": t.updated_at, "source_ref": t.source_ref,
        "defer_until": t.defer_until, "user_note": t.user_note, "last_error": t.last_error,
    }


def cmd_add(args, cfg):
    store = open_store(cfg)
    try:
        repo = str(Path(args.repo).resolve())
        metadata = {"urgent": args.urgent}
        task = Task(
            id=results_task_id(repo, args.title),
            title=args.title,
            repo=repo,
            description=args.description or "",
            origin=args.origin,
            severity=args.severity,
            state="ready" if args.ready else "inbox",
            priority=args.priority,
            execution_mode=args.mode,
            verification=args.verification or "",
            acceptance=args.acceptance or "",
            source_ref=args.source or f"{repo}/.devin/RESULTS.md: {args.title}",
            max_attempts=args.max_attempts,
            metadata=metadata,
        )
        existing = store.get(task.id)
        if existing:
            print_json({"existing": task_json(existing)})
            return
        append_task_to_results(task)
        store.upsert_task(task)
        write_handoff(store, handoff_path(cfg), reason="cli-add")
        print_json({"added": task_json(task)})
    finally:
        store.close()


def cmd_list(args, cfg):
    store = open_store(cfg)
    try:
        states = args.states.split(",") if args.states else None
        tasks = sorted(store.list_tasks(states=states, repo=args.repo), key=lambda t: (t.state, t.created_at))
        if args.json:
            print_json([task_json(t) for t in tasks])
        else:
            for t in tasks:
                print(f"{t.id}\t{t.state}\t{t.origin}/{t.severity}\t{t.repo}\t{t.title}")
    finally:
        store.close()


def cmd_status(args, cfg):
    store = open_store(cfg)
    try:
        data = {
            "task_ssot": "各対象リポジトリの .devin/RESULTS.md",
            "repository_registry": str(db_path(cfg)),
            "summary": queue_summary(store),
            "next": task_json(next_task(store)),
            "active_runs": [dict(r) for r in store.active_runs()],
            "unread_notifications": len(store.unread_notifications()),
        }
        print_json(data)
    finally:
        store.close()


def cmd_next(args, cfg):
    store = open_store(cfg)
    try:
        print_json({"next": task_json(next_task(store)), "eligible": [task_json(t) for t in eligible_tasks(store)[:10]]})
    finally:
        store.close()


def cmd_import_results(args, cfg):
    store = open_store(cfg)
    try:
        imported = import_results(store, args.path, str(Path(args.repo).resolve()))
        write_handoff(store, handoff_path(cfg), reason="import-results")
        print_json({"imported": [task_json(t) for t in imported], "count": len(imported)})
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
        for local, gh in targets:
            imported.extend(sync_repo(store, github_repo=gh, local_repo=str(Path(local).resolve())))
        write_handoff(store, handoff_path(cfg), reason="sync-github")
        print_json({"imported": [task_json(t) for t in imported], "count": len(imported)})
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
            raise SystemExit(
                "対象 repo の GitHub mapping が config にないか、Issue の repository と一致しません"
            )
        print_json(report_completed_result(store, args.task_id))
    finally:
        store.close()


def cmd_prepare_next(args, cfg):
    store = open_store(cfg)
    try:
        result = run_next_once(store, cfg, execute=False)
        if result.get("task"):
            result["task"] = task_json(result["task"])
        for key in ("prompt", "handoff"):
            if key in result:
                result[key] = str(result[key])
        print_json(result)
    finally:
        store.close()


def cmd_run_one(args, cfg):
    lock = QueueLock(state_dir(cfg) / "orchestrator.lock")
    with lock:
        store = open_store(cfg)
        try:
            result = run_next_once(store, cfg, execute=args.execute)
            if result.get("task"):
                result["task"] = task_json(result["task"])
            for key in ("prompt", "handoff"):
                if key in result:
                    result[key] = str(result[key])
            write_handoff(store, handoff_path(cfg), reason="after-run-one")
            print_json(result)
        finally:
            store.close()


def cmd_resume_due(args, cfg):
    """期限が来た rate-limit 再開候補だけを処理する。Task Scheduler からの実行を想定。"""
    lock = QueueLock(state_dir(cfg) / "orchestrator.lock")
    with lock:
        store = open_store(cfg)
        try:
            candidate = rate_limit_resume_candidate(store)
            if not candidate:
                print_json({"status": "empty", "message": "自動再開待ちの課題はありません"})
                return
            due = any(task.id == candidate.id for task in eligible_tasks(store))
            if not due:
                print_json({
                    "status": "waiting",
                    "task": task_json(candidate),
                    "defer_until": candidate.defer_until,
                    "message": "再開時刻に達していません",
                })
                return
            if not args.execute:
                print_json({
                    "status": "due",
                    "task": task_json(candidate),
                    "message": "再開時刻です。実行するには --execute を付けてください",
                })
                return
            result = run_next_once(store, cfg, execute=True)
            if result.get("task"):
                result["task"] = task_json(result["task"])
            for key in ("prompt", "handoff"):
                if key in result:
                    result[key] = str(result[key])
            write_handoff(store, handoff_path(cfg), reason="after-rate-limit-resume")
            print_json(result)
        finally:
            store.close()


def cmd_install_auto_resume(args, cfg):
    root = Path(__file__).resolve().parents[1]
    state = state_dir(cfg)
    state.mkdir(parents=True, exist_ok=True)
    log_path = state / "auto-resume.log"
    wrapper = state / "auto-resume.cmd"
    config_arg = f' --config "{cfg["configPath"]}"' if cfg.get("configPath") else ""
    wrapper.write_text(
        "@echo off\r\n"
        f'cd /d "{root}"\r\n'
        f'"{sys.executable}" -m task_queue{config_arg} resume-due --execute >> "{log_path}" 2>&1\r\n',
        encoding="utf-8",
    )
    schedule_command = [
        "schtasks", "/Create", "/TN", args.task_name,
        "/SC", "MINUTE", "/MO", str(args.interval), "/TR", f'"{wrapper}"', "/F",
    ]
    if args.print_only:
        print_json({
            "status": "prepared",
            "wrapper": str(wrapper),
            "log": str(log_path),
            "schedule_command": schedule_command,
            "message": "登録せず内容だけを表示しました",
        })
        return
    try:
        completed = subprocess.run(schedule_command, capture_output=True, text=True, check=False)
    except OSError as exc:
        print_json({
            "status": "error",
            "wrapper": str(wrapper),
            "error": str(exc),
            "schedule_command": schedule_command,
        })
        return
    print_json({
        "status": "installed" if completed.returncode == 0 else "error",
        "wrapper": str(wrapper),
        "log": str(log_path),
        "interval_minutes": args.interval,
        "stdout": completed.stdout.strip(),
        "stderr": completed.stderr.strip(),
        "returncode": completed.returncode,
    })


def cmd_claim_next(args, cfg):
    """Atomically claim the next task for a main-AI orchestration session."""
    lock = QueueLock(state_dir(cfg) / "orchestrator.lock")
    with lock:
        store = open_store(cfg)
        try:
            from .scheduler import next_task
            from .runner import prepare_prompt
            if store.active_runs() or store.list_tasks(states=["running"]):
                print_json({"status": "busy", "message": "別の課題を実行中です"})
                return
            task = next_task(store)
            if not task:
                print_json({"status": "empty"})
                return
            write_handoff(store, handoff_path(cfg), reason="before-claim")
            try:
                run_id = store.start_run(task.id)
            except RuntimeError as exc:
                print_json({"status": "busy", "message": str(exc)})
                return
            run_dir, prompt, handoff = prepare_prompt(task, cfg)
            store.update_run(run_id, prompt_path=str(prompt), handoff_path=str(handoff), result_path=str(run_dir / "result.json"))
            print_json({
                "status": "claimed",
                "run_id": run_id,
                "task": task_json(task),
                "prompt": str(prompt),
                "handoff": str(handoff),
                "result_json": str(run_dir / "result.json"),
                "result_md": str(run_dir / "result.md"),
            })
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
        store.finish_run(args.run_id, args.status, summary=args.summary or "", error=args.error or "")
        if args.status == "completed":
            store.set_state(task_id, "done", summary=args.summary or "")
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
        rows = [dict(r) for r in store.unread_notifications()]
        if args.mark_all_read:
            for row in rows:
                store.mark_notification_read(row["id"])
        print_json({"path": str(path), "unread": rows})
    finally:
        store.close()


def cmd_watch(args, cfg, *, quiet=False):
    """Watchdog pass: regenerate handoff and flag stale active run records.

    This does not kill user sessions.  It makes interruption recoverable and
    visible; direct ACP runs additionally update heartbeats in the runs table.
    """
    store = open_store(cfg)
    try:
        timeout = int(cfg.get("heartbeatTimeoutSec", 1200))
        now = time.time()
        stale = []
        for row in store.active_runs():
            try:
                hb = row["heartbeat_at"]
                from datetime import datetime, timezone
                dt = datetime.fromisoformat(hb.replace("Z", "+00:00"))
                age = now - dt.timestamp()
            except Exception:
                age = timeout + 1
            if age > timeout:
                stale.append(dict(row))
                store.update_run(row["run_id"], status="stalled", error="heartbeat timeout")
                task = store.get(row["task_id"])
                if task and task.state == "running":
                    from .runner import git_dirty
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
                store.notify(f"{row['task_id']}: 実行が停止した可能性があります。引き継ぎMDから再開してください", task_id=row["task_id"], level="warning")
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


def cmd_init_config(args, cfg):
    example = Path(__file__).resolve().parents[1] / "config" / "config.example.json"
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not args.force:
        raise SystemExit(f"既に存在します: {target}")
    target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    print_json({"created": str(target)})


def cmd_gui(args, cfg):
    from .gui import main as gui_main
    gui_main(args.config)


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
    p = argparse.ArgumentParser(prog="task_queue", description="KASUGAI Devin task orchestrator")
    p.add_argument("--config", help="config JSON path")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init-config")
    s.add_argument("output")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_init_config)

    sub.add_parser("gui", help="旧 Tkinter GUI 試作を起動 (製品 UI は Tauri)").set_defaults(func=cmd_gui)

    s = sub.add_parser("add")
    s.add_argument("title")
    s.add_argument("--repo", required=True)
    s.add_argument("--description", default="")
    s.add_argument("--origin", choices=["user", "verification", "system"], default="user")
    s.add_argument("--severity", choices=["none", "blocker", "critical", "major", "minor"], default="none")
    s.add_argument("--priority", type=int, default=0)
    s.add_argument("--mode", choices=["attended", "unattended", "cloud", "manual"], default="attended")
    s.add_argument("--verification", default="")
    s.add_argument("--acceptance", default="")
    s.add_argument("--source", default="manual-cli")
    s.add_argument("--max-attempts", type=int, default=2)
    s.add_argument("--urgent", action="store_true")
    s.add_argument("--inbox", dest="ready", action="store_false")
    s.add_argument("--ready", dest="ready", action="store_true")
    s.set_defaults(func=cmd_add, ready=True)

    s = sub.add_parser("list")
    s.add_argument("--states", default="")
    s.add_argument("--repo", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    sub.add_parser("status").set_defaults(func=cmd_status)
    sub.add_parser("next").set_defaults(func=cmd_next)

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

    s = sub.add_parser("report-github-result", help="完了した課題の結果だけを GitHub Issue へコメント")
    s.add_argument("task_id")
    s.set_defaults(func=cmd_report_github_result)

    sub.add_parser("prepare-next").set_defaults(func=cmd_prepare_next)

    s = sub.add_parser("run-one")
    s.add_argument("--execute", action="store_true", help="ACP 経由で実際に実行(実験的)")
    s.set_defaults(func=cmd_run_one)

    s = sub.add_parser("resume-due", help="期限が来た rate-limit 課題だけを再開")
    s.add_argument("--execute", action="store_true", help="ACP 経由で実際に実行")
    s.set_defaults(func=cmd_resume_due)

    s = sub.add_parser("install-auto-resume", help="Windows Task Scheduler に自動再開確認を登録")
    s.add_argument("--interval", type=int, default=5, help="確認間隔(分)")
    s.add_argument("--task-name", default="KasugaiDevinAutoResume")
    s.add_argument("--print-only", action="store_true", help="登録せず生成内容だけを表示")
    s.set_defaults(func=cmd_install_auto_resume)

    sub.add_parser("claim-next", help="次の課題を main-AI 用に原子的に確保").set_defaults(func=cmd_claim_next)

    s = sub.add_parser("finish-run", help="claim-next で確保した実行を完了処理")
    s.add_argument("run_id")
    s.add_argument("--status", choices=["completed", "failed", "needs_user", "interrupted", "stalled"], required=True)
    s.add_argument("--summary", default="")
    s.add_argument("--error", default="")
    s.add_argument("--note", default="")
    s.add_argument("--retry", action="store_true", help="失敗時に max_attempts 内なら ready へ戻す")
    s.add_argument(
        "--retry-after-seconds", "--provider-wait-seconds",
        dest="retry_after_seconds", type=int, default=None,
        help="提供者が指定した待機秒数。rate limit 時はさらに rateLimitBufferSec を加算",
    )
    s.set_defaults(func=cmd_finish_run)

    s = sub.add_parser("heartbeat", help="実行中課題の稼働と引き継ぎMDを更新")
    target = s.add_mutually_exclusive_group(required=True)
    target.add_argument("--run-id", default="")
    target.add_argument("--task-id", default="")
    s.set_defaults(func=cmd_heartbeat)

    for name, state in [
        ("done", "done"), ("block", "blocked"), ("needs-user", "needs_user"),
        ("ready", "ready"), ("defer", "deferred"), ("cancel", "cancelled"),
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
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    args.func(args, cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
