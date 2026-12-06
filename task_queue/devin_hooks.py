"""Devin lifecycle hook integration backed by repository RESULTS.md ledgers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, TextIO

from .cli_command import hook_entry_path, launcher_command
from .config import handoff_path, state_dir
from .handoff import write_handoff
from .models import Task, lineage_root_id, utcnow
from .results_io import import_results
from .store import TaskStore
from .worker_control import parse_task_worker_control_prompt

MAX_PROMPT_STORE_CHARS = 8000


def _record_task_worker_control_prompt(
    store: TaskStore,
    cfg: dict[str, Any],
    payload: dict[str, Any],
    control: dict[str, str],
) -> None:
    """Bind a dedicated worker session to its pre-claimed run.

    The initial `--prompt-file` submission is a control prompt, not a new user
    task.  Recording the session id lets Stop/SessionEnd hooks and heartbeat
    recovery treat the worker as the owner of exactly that run.
    """
    session_id = str(payload.get("session_id") or "")
    prompt_id = str(payload.get("prompt_id") or "")
    run_id = control["run_id"]
    task_id = control["task_id"]
    status = "missing-run"
    row = store.find_run(run_id)
    if row and row["task_id"] == task_id and row["status"] == "running":
        store.update_run(run_id, session_id=session_id)
        store.heartbeat(run_id)
        task = store.get(task_id)
        if task:
            hook = task.metadata.get("_devin_hook", {})
            if not isinstance(hook, dict):
                hook = {}
            hook.update({
                "session_id": session_id,
                "prompt_id": prompt_id,
                "event": "TaskWorkerControl",
                "task_worker": True,
            })
            task.metadata["_devin_hook"] = hook
            store._persist_task(task)
        status = "bound"
        write_handoff(store, handoff_path(cfg), reason=f"task-worker-bound:{task_id}")
    elif row:
        status = "run-mismatch-or-closed"
    try:
        path = state_dir(cfg) / "task-worker-events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        audit = {
            "at": utcnow(),
            "session_id": session_id,
            "prompt_id": prompt_id,
            "task_id": task_id,
            "run_id": run_id,
            "status": status,
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit, ensure_ascii=False, separators=(",", ":")) + chr(10))
    except OSError:
        # Hook admission must never fail because an audit append failed.
        pass


def compact_print(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def read_hook_payload(stream: TextIO | None = None) -> dict[str, Any]:
    stream = stream or sys.stdin
    raw = stream.read()
    if not raw.strip():
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _normalize_repo(repo: str) -> str:
    return repo.strip().replace("/", "\\").rstrip("\\").casefold()


def _same_repo(left: str, right: str) -> bool:
    return _normalize_repo(left) == _normalize_repo(right)


def _project_repo() -> str:
    root = os.environ.get("DEVIN_PROJECT_DIR") or os.getcwd()
    return str(Path(root).resolve())


def _prompt_title(prompt: str) -> str:
    first = next((line.strip() for line in prompt.splitlines() if line.strip()), "Devin セッション入力")
    first = re.sub(r"\s+", " ", first)
    return first if len(first) <= 72 else first[:67].rstrip() + "…"


def _prompt_task_id(repo: str, session_id: str, prompt_id: str, prompt: str) -> str:
    identity = prompt_id or hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
    digest = hashlib.sha256(f"{repo}\0{session_id}\0{identity}".encode("utf-8")).hexdigest()[:12]
    return f"devin-prompt-{digest}"


def _session_run(store: TaskStore, session_id: str):
    if not session_id:
        return None
    for row in store.active_runs():
        if row["session_id"] == session_id:
            return row
    return None


def _session_waiting_task(store: TaskStore, session_id: str) -> Task | None:
    if not session_id:
        return None
    matches = []
    for task in store.list_tasks(states=["inbox", "ready", "needs_user", "blocked", "deferred"]):
        hook = task.metadata.get("_devin_hook", {})
        if isinstance(hook, dict) and hook.get("session_id") == session_id:
            matches.append(task)
    if not matches:
        return None
    return sorted(matches, key=lambda task: task.created_at)[-1]


def _record_session_prompt(store: TaskStore, task: Task, session_id: str, prompt_id: str, prompt: str, payload: dict[str, Any], **extra: Any) -> Task:
    marker = f"devin-hook prompt_id={prompt_id}" if prompt_id else ""
    already_recorded = bool(
        marker
        and any(marker in str(item.get("body", "")) for item in task.metadata.get("_messages", []))
    )
    if not already_recorded:
        prefix = f"[devin-hook prompt_id={prompt_id} session_id={session_id}]\n" if prompt_id else ""
        store.add_task_message(task.id, prefix + prompt[:MAX_PROMPT_STORE_CHARS], speaker="user")
        task = store.get(task.id) or task
    task.metadata["_devin_hook"] = {
        "session_id": session_id,
        "prompt_id": prompt_id,
        "last_prompt_at": payload.get("hook_event_time", ""),
        **extra,
    }
    store._persist_task(task)
    return store.get(task.id) or task


def _legacy_unowned_run(store: TaskStore, repo: str):
    """Find a single active pre-hook run in this repo so it can be adopted.

    Runs created before session-aware hooks have an empty session_id.  Adopting
    the single matching run keeps direct interactive sessions visible instead of
    queueing every follow-up behind a phantom runner.  Runs in other repos or
    multiple active runs are never adopted.
    """
    active = store.active_runs()
    if len(active) != 1 or active[0]["session_id"]:
        return None
    task = store.get(active[0]["task_id"])
    if task and _same_repo(task.repo, repo):
        return active[0]
    return None


def _hook_context(status: str, task: Task, run_id: str, cfg: dict[str, Any]) -> str:
    launcher = launcher_command(cfg)
    finish_completed = (
        f'{launcher} finish-run {run_id} --status completed '
        '--summary "実施内容と検証結果を記入"'
    )
    finish_needs_user = (
        f'{launcher} finish-run {run_id} --status needs_user '
        '--note "ユーザーへ確認したい内容を記入"'
    )
    finish_failed = (
        f'{launcher} finish-run {run_id} --status failed '
        '--error "ブロッカーを記入"'
    )
    heartbeat = f"{launcher} heartbeat --run-id {run_id}"
    root_id = lineage_root_id(task)
    add_new = (
        f'{launcher} add "新規課題タイトル" --repo "{task.repo}" --description "詳細" '
        f'--origin verification --severity major --parent-task-id {root_id}'
    )
    state_text = {
        "running": "running（実行中）",
        "attached": "running（既存実行中課題へ追加入力として記録）",
        "queued": "ready（別run実行中のため待機）",
    }.get(status, status)
    lines = [
        "KASUGAI Devin lifecycle hook がこのユーザー入力を RESULTS 課題として登録しました。",
        f"- repo: {task.repo}",
        f"- task_id: {task.id}",
        f"- state: {state_text}",
    ]
    if run_id:
        lines.extend([
            f"- run_id: {run_id}",
            "重複して同じ入力を別課題として登録しないでください。",
            "重要: 作業が完了・判断待ち・失敗のいずれかになるまで、この run を running のまま残して停止しないでください。停止前に必ず次のいずれかを実行してください:",
            f"  完了: {finish_completed}",
            f"  判断待ち: {finish_needs_user}",
            f"  失敗/ブロッカー: {finish_failed}",
            f"長時間作業では節目ごとに heartbeat を実行: {heartbeat}",
        ])
    else:
        lines.append("別の run が実行中なので、この入力は ready 課題として待機します。現在runを勝手に中断しないでください。")
    lines.extend([
        "作業中に発見した新規課題・回帰は現在課題へ混ぜず、対象 repo の RESULTS.md に別課題として登録してください。CLI例:",
        f"  {add_new}",
    ])
    return "\n".join(lines)


def _hook_response(event: str, context: str, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": context,
        },
        "kasugaiDevin": result,
    }



def _waiting_task_context(task: Task, cfg: dict[str, Any]) -> str:
    launcher = launcher_command(cfg)
    return "\n".join([
        "KASUGAI Devin lifecycle hook がこの入力を既存課題への返信として記録しました。",
        f"- repo: {task.repo}",
        f"- task_id: {task.id}",
        f"- state: {task.state}",
        "重複して別課題として登録しないでください。",
        "この課題を続ける場合は、最初に次を実行して新しい run_id を取得してください:",
        f"  {launcher} resume-task {task.id}",
        "返された run_id で heartbeat/finish-run を行い、他の課題は処理しないでください。",
        "別の run が実行中で busy と返った場合は中断せず、実行中 run の完了を待ってください。",
    ])

def capture_user_prompt(store: TaskStore, cfg: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    prompt = str(payload.get("prompt") or "").strip()
    worker_control = parse_task_worker_control_prompt(prompt)
    if worker_control is not None:
        _record_task_worker_control_prompt(store, cfg, payload, worker_control)
        return {}
    if not prompt or prompt.startswith("/"):
        return {}

    session_id = str(payload.get("session_id") or "")
    prompt_id = str(payload.get("prompt_id") or "")
    repo = _project_repo()
    already_registered = any(_same_repo(str(item.get("repo", "")), repo) for item in store.list_repositories())
    repo = store.register_repository(repo)
    if not already_registered:
        import_results(store, Path(repo) / ".devin" / "RESULTS.md", repo)
    row = _session_run(store, session_id)
    adopted_legacy = False
    if row is None:
        row = _legacy_unowned_run(store, repo)
        adopted_legacy = row is not None
        if row is not None and session_id:
            store.update_run(row["run_id"], session_id=session_id)

    if row is not None:
        run_id = row["run_id"]
        task = store.get(row["task_id"])
        if task is None:
            return {}
        task = _record_session_prompt(
            store, task, session_id, prompt_id, prompt, payload,
            adopted_legacy_run=adopted_legacy,
        )
        store.heartbeat(run_id)
        write_handoff(store, handoff_path(cfg), reason=f"devin-hook-prompt-attached:{task.id}")
        result = {
            "status": "attached",
            "task_id": task.id,
            "run_id": run_id,
            "repo": task.repo,
            "adopted_legacy_run": adopted_legacy,
        }
        return _hook_response("UserPromptSubmit", _hook_context("attached", task, run_id, cfg), result)

    waiting_task = _session_waiting_task(store, session_id)
    if waiting_task is not None:
        waiting_task = _record_session_prompt(store, waiting_task, session_id, prompt_id, prompt, payload)
        write_handoff(store, handoff_path(cfg), reason=f"devin-hook-prompt-waiting-attached:{waiting_task.id}")
        result = {"status": "queued-attached", "task_id": waiting_task.id, "run_id": "", "repo": waiting_task.repo}
        return _hook_response("UserPromptSubmit", _waiting_task_context(waiting_task, cfg), result)

    task_id = _prompt_task_id(repo, session_id, prompt_id, prompt)
    task = store.get(task_id)
    if task is None:
        task = Task(
            id=task_id,
            title=_prompt_title(prompt),
            repo=repo,
            description=(
                "Devin lifecycle hook がユーザー入力を自動登録しました。\n"
                f"session_id: {session_id}\n"
                f"prompt_id: {prompt_id}\n\n"
                "ユーザー入力:\n" + prompt[:MAX_PROMPT_STORE_CHARS]
            ),
            origin="user",
            severity="none",
            state="ready",
            acceptance="ユーザー入力で要求された内容を満たす",
            verification="変更内容に応じたテスト・ビルド・動作確認",
            source_ref=f"devin-hook:{session_id}:{prompt_id}",
            metadata={
                "urgent": False,
                "_devin_hook": {
                    "session_id": session_id,
                    "prompt_id": prompt_id,
                    "event": "UserPromptSubmit",
                },
            },
        )
        store.upsert_task(task)

    if store.active_runs():
        write_handoff(store, handoff_path(cfg), reason=f"devin-hook-prompt-queued:{task.id}")
        result = {"status": "queued", "task_id": task.id, "run_id": "", "repo": task.repo}
        return _hook_response("UserPromptSubmit", _hook_context("queued", task, "", cfg), result)

    if task.state != "ready":
        write_handoff(store, handoff_path(cfg), reason=f"devin-hook-prompt-existing:{task.id}")
        result = {"status": f"existing-{task.state}", "task_id": task.id, "run_id": "", "repo": task.repo}
        return _hook_response("UserPromptSubmit", _hook_context("queued", task, "", cfg), result)

    run_id = store.start_run(task.id, session_id=session_id)
    task = store.get(task.id) or task
    write_handoff(store, handoff_path(cfg), reason=f"devin-hook-prompt-started:{task.id}")
    result = {"status": "running", "task_id": task.id, "run_id": run_id, "repo": task.repo}
    return _hook_response("UserPromptSubmit", _hook_context("running", task, run_id, cfg), result)


def stop_hook_result(store: TaskStore, cfg: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    session_id = str(payload.get("session_id") or "")
    row = _session_run(store, session_id)
    if row is None:
        return {}
    task = store.get(row["task_id"])
    title = task.title if task else row["task_id"]
    launcher = launcher_command(cfg)
    reason = (
        f"KASUGAI Devin の実行中課題 `{row['task_id']}` ({title}) が RESULTS 上 still running です。"
        "停止前に completed / needs_user / failed のいずれかで run を閉じてください。\n"
        f"完了例: {launcher} finish-run {row['run_id']} --status completed --summary \"実施内容と検証結果\"\n"
        f"判断待ち例: {launcher} finish-run {row['run_id']} --status needs_user --note \"確認したい内容\"\n"
        f"失敗例: {launcher} finish-run {row['run_id']} --status failed --error \"ブロッカー\""
    )
    return {"decision": "block", "reason": reason}


def end_session_runs(store: TaskStore, cfg: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    session_id = str(payload.get("session_id") or "")
    if not session_id:
        return {}
    ended = []
    for row in list(store.active_runs()):
        if row["session_id"] != session_id:
            continue
        run_id = row["run_id"]
        task = store.get(row["task_id"])
        message = "Devin session ended before finish-run; RESULTS を ready に戻しました"
        store.finish_run(run_id, "interrupted", error=message)
        if task and task.state == "running":
            if task.attempts >= task.max_attempts:
                store.set_state(task.id, "blocked", error=message)
                state = "blocked"
            else:
                store.set_state(task.id, "ready", error=message)
                state = "ready"
            store.notify(f"{task.id}: {message}", task_id=task.id, level="warning")
            ended.append({"task_id": task.id, "run_id": run_id, "state": state})
    if ended:
        write_handoff(store, handoff_path(cfg), reason="devin-hook-session-end")
    return {"kasugaiDevin": {"ended": ended}}


def hook_command(action: str, cfg: dict[str, Any] | None = None, *, timeout: int = 10) -> dict[str, Any]:
    # The generated command intentionally does not inherit a config path: hooks
    # must work from every target repo even when the current checkout moves.
    command = f'"{sys.executable}" "{hook_entry_path()}" {action}'
    return {"type": "command", "command": command, "timeout": timeout}


def _merge_hooks(data: dict[str, Any], *, path: Path, changed: bool) -> bool:
    desired = {
        "UserPromptSubmit": ("hook-user-prompt", 10),
        "Stop": ("hook-stop", 6),
        "SessionEnd": ("hook-session-end", 10),
    }
    for event, (action, timeout) in desired.items():
        command = hook_command(action, timeout=timeout)["command"]
        groups = data.setdefault(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"{event} hook の形式が不正です: {path}")
        exists = any(
            isinstance(group, dict)
            and any(
                isinstance(item, dict) and item.get("command") == command
                for item in group.get("hooks", [])
            )
            for group in groups
        )
        if not exists:
            groups.append({"matcher": "", "hooks": [hook_command(action, timeout=timeout)]})
            changed = True
    return changed


def install_hooks(repo: str) -> dict[str, Any]:
    root = Path(repo).resolve()
    if not root.is_dir():
        raise ValueError(f"リポジトリが見つかりません: {repo}")
    hook_path = root / ".devin" / "hooks.v1.json"
    data: dict[str, Any] = {}
    if hook_path.exists() and hook_path.read_text(encoding="utf-8").strip():
        loaded = json.loads(hook_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"hooks.v1.json がオブジェクトではありません: {hook_path}")
        data = loaded
    changed = _merge_hooks(data, path=hook_path, changed=not hook_path.exists())
    if changed:
        hook_path.parent.mkdir(parents=True, exist_ok=True)
        hook_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"path": str(hook_path), "changed": changed}


def user_config_path() -> Path:
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "devin" / "config.json"
    return Path.home() / ".config" / "devin" / "config.json"


def install_user_hooks() -> dict[str, Any]:
    """Install the hooks once in Devin's user config so every project is covered."""
    config_path = user_config_path()
    data: dict[str, Any] = {}
    if config_path.exists() and config_path.read_text(encoding="utf-8").strip():
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Devin user config がオブジェクトではありません: {config_path}")
        data = loaded
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"hooks の形式が不正です: {config_path}")
    changed = _merge_hooks(hooks, path=config_path, changed=not config_path.exists())
    if changed:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"path": str(config_path), "changed": changed}
