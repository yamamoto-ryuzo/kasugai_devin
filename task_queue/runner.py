"""Task preparation, execution supervision, and watchdog helpers."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import threading
import time
from typing import Any

from .acp import AcpClient, AcpError
from .config import handoff_path, notifications_path, state_dir
from .handoff import write_handoff
from .models import utcnow
from .rate_limit import extract_wait_seconds
from .scheduler import next_task
from .store import TaskStore


class QueueLock:
    def __init__(self, path: Path):
        self.path = path
        self.fd: int | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                self.fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, json.dumps({"pid": os.getpid(), "created_at": utcnow()}).encode("utf-8"))
                return True
            except FileExistsError:
                try:
                    lock = json.loads(self.path.read_text(encoding="utf-8"))
                    pid = int(lock.get("pid", 0))
                    os.kill(pid, 0)
                    return False
                except ProcessLookupError:
                    try:
                        self.path.unlink()
                    except FileNotFoundError:
                        pass
                except (PermissionError, ValueError, OSError, json.JSONDecodeError):
                    # Do not remove a lock whose owner cannot be disproved.
                    return False
        return False

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def __enter__(self) -> "QueueLock":
        if not self.acquire():
            raise RuntimeError(f"別のオーケストレーターが実行中です: {self.path}")
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def git_dirty(repo: str) -> bool | None:
    """True=dirty, False=clean, None=not a git repo or unknown."""
    try:
        out = subprocess.check_output(
            ["git", "-C", repo, "status", "--porcelain"],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
    except Exception:
        return None
    return bool(out.strip())


def permission_handler_factory(cfg: dict[str, Any], task_repo: str, on_needs_user=None):
    allow = tuple(cfg.get("autoAllowCommands", []))

    def handler(params: dict[str, Any]) -> str | None:
        options = params.get("options") or []
        allow_options = [o for o in options if str(o.get("kind", "")).startswith("allow")]
        if not allow_options:
            return None
        subject = params.get("subject") or {}
        command = ""
        if isinstance(subject, dict):
            command = str(subject.get("command") or "")
        shell_tokens = (";", "&&", "||", "|", ">", "<", "`", "$", "\n", "\r")
        if command and not any(token in command for token in shell_tokens):
            try:
                command_tokens = shlex.split(command, posix=False)
            except ValueError:
                command_tokens = []
            for configured in allow:
                try:
                    safe_tokens = shlex.split(configured, posix=False)
                except ValueError:
                    safe_tokens = []
                if safe_tokens and command_tokens[:len(safe_tokens)] == safe_tokens:
                    return str(allow_options[0].get("optionId"))
        if on_needs_user:
            title = str(params.get("title") or "ACP 操作の許可")
            description = str(params.get("description") or "")
            on_needs_user(f"{title}: {description}".strip())
        return None

    return handler


def build_worker_prompt(task, run_dir: Path, handoff: Path, conversation=None) -> str:
    result_json = run_dir / "result.json"
    result_md = run_dir / "result.md"
    conversation_lines = [
        f"- [{entry['created_at']}] {entry['speaker']} ({entry['kind']}): {entry['body']}"
        for entry in (conversation or [])
    ]
    conversation_text = "\n".join(conversation_lines) or "(保存済みの通知/返信はありません)"
    return f"""# KASUGAI Devin 課題実行依頼

あなたはメイン AI の1課題専任ワーカーです。会話全体ではなく、この課題だけを処理してください。

## 課題
- id: `{task.id}`
- title: {task.title}
- repo: `{task.repo}`
- origin: {task.origin}
- severity: {task.severity}
- source: {task.source_ref or '(なし)'}

## 詳細
{task.description or '(詳細なし)'}

## 確認待ちメモ
{task.user_note or '(なし)'}

## 確認チャット/通知の経緯
{conversation_text}

## 受け入れ条件/検証
{task.acceptance or '(未指定)'}
{task.verification or '(未指定)'}

## 必須手順
1. 最初に対象リポジトリの `AGENTS.md`、`.devin/RESULTS.md`、必要なら `.devin/RESULTS.archive.md` を読む。
2. 作業はこの課題に限定する。新規課題・回帰を見つけたら今の課題に混ぜず、対象リポジトリの `.devin/RESULTS.md` に別課題として追加する。
3. 実装/修正だけでなく、可能な範囲で検証(テスト・ビルド・動作確認)を行う。
4. 人の判断が必要な場合は推測で進めず、判断材料と選択肢を整理して `status` を `needs_user` にする。
5. 完了/失敗/判断待ちにかかわらず、最後に以下2ファイルを必ず書く。
   - `{result_json}` : JSON で `{{"status":"success|failed|needs_user","summary":"...","verification":"...","user_question":"..."}}`
   - `{result_md}` : 人間向けの短い結果報告
6. 対象リポジトリの `.devin/RESULTS.md` も従来スキルの約束に従って更新する。
7. push・release・破壊的操作は明示的に指示されていない限り行わない。

## オーケストレーション状態
{handoff}
"""


def prepare_prompt(task, cfg: dict[str, Any], conversation=None) -> tuple[Path, Path, Path]:
    run_dir = state_dir(cfg) / "runs" / f"{task.id}-{int(time.time())}"
    run_dir.mkdir(parents=True, exist_ok=True)
    handoff = handoff_path(cfg)
    prompt = run_dir / "prompt.md"
    prompt.write_text(
        build_worker_prompt(task, run_dir, handoff, conversation=conversation),
        encoding="utf-8",
    )
    return run_dir, prompt, handoff


def write_notifications_file(store: TaskStore, cfg: dict[str, Any]) -> Path:
    rows = store.unread_notifications()
    path = notifications_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# ユーザー確認が必要な通知", ""]
    if not rows:
        lines.append("未読通知はありません。")
    for row in rows:
        lines.append(f"- `{row['id']}` [{row['level']}] {row['message']}")
        if row["task_id"]:
            lines.append(f"  - task: `{row['task_id']}`")
        lines.append(f"  - created: {row['created_at']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read_result(run_dir: Path) -> dict[str, Any] | None:
    path = run_dir / "result.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"status": "failed", "summary": f"result.json を解釈できません: {exc}"}


def requeue_task_after_failure(store: TaskStore, cfg: dict[str, Any], task, error: str) -> dict[str, Any]:
    retry_wait = extract_wait_seconds(error)
    if task.attempts < task.max_attempts and retry_wait is not None:
        scheduled = store.schedule_rate_limit_retry(
            task.id,
            wait_seconds=retry_wait,
            error=error,
            buffer_seconds=int(cfg.get("rateLimitBufferSec", 600)),
        )
        return {
            "rate_limited": True,
            "retry_wait_seconds": retry_wait,
            "defer_until": scheduled.defer_until,
        }
    if task.attempts >= task.max_attempts:
        store.set_state(task.id, "blocked", error=error)
    else:
        store.set_state(task.id, "ready", error=error)
    return {"rate_limited": False}


def run_next_once(store: TaskStore, cfg: dict[str, Any], *, execute: bool = False) -> dict[str, Any]:
    """Run or prepare exactly one task.

    In the normal deployment, `execute=False` is used by a human/main-AI driven
    workflow.  `execute=True` is the experimental EXE→ACP direct execution path.
    """
    if execute and (store.active_runs() or store.list_tasks(states=["running"])):
        return {"status": "busy", "message": "別の課題を実行中です"}
    task = next_task(store)
    if not task:
        return {"status": "empty", "message": "実行可能な課題はありません"}
    if execute and not Path(cfg.get("devinExe", "")).is_file():
        return {
            "status": "unavailable",
            "task": task,
            "message": f"Devin ACP executable が見つかりません: {cfg.get('devinExe', '')}",
        }
    dirty = git_dirty(task.repo)
    if execute and dirty:
        store.set_state(task.id, "blocked", error="git worktree が clean ではないため自動実行を停止")
        store.notify(f"{task.id}: worktree が未コミットのため自動実行できません", task_id=task.id, level="warning")
        write_notifications_file(store, cfg)
        return {"status": "blocked", "task": task, "reason": "dirty-worktree"}
    write_handoff(store, handoff_path(cfg), reason="before-run")
    run_dir, prompt, handoff = prepare_prompt(
        task, cfg, conversation=store.task_conversation(task.id)
    )
    if not execute:
        return {"status": "prepared", "task": task, "prompt": prompt, "handoff": handoff, "dirty": dirty}

    try:
        run_id = store.start_run(task.id)
    except RuntimeError as exc:
        return {"status": "busy", "task": task, "message": str(exc)}
    log_path = run_dir / "acp-events.jsonl"
    store.update_run(run_id, prompt_path=str(prompt), handoff_path=str(handoff), log_path=str(log_path))

    def event_handler(msg):
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
        # The ACP reader invokes callbacks on its own thread; use an independent
        # SQLite connection instead of sharing the main thread's connection.
        from .store import TaskStore
        beat_store = TaskStore(store.path)
        try:
            beat_store.heartbeat(run_id)
        finally:
            beat_store.close()

    permission_questions: list[str] = []
    client = AcpClient(
        cfg["devinExe"],
        permission_handler=permission_handler_factory(
            cfg, task.repo, on_needs_user=permission_questions.append
        ),
        event_handler=event_handler,
    )
    stop_heartbeat = threading.Event()

    def heartbeat_loop():
        from .store import TaskStore
        while not stop_heartbeat.wait(30):
            beat_store = TaskStore(store.path)
            try:
                beat_store.heartbeat(run_id)
            finally:
                beat_store.close()

    heartbeat_thread = threading.Thread(target=heartbeat_loop, daemon=True)
    try:
        client.initialize()
        session_id = client.new_session(task.repo, additional_dirs=["C:/devin"])
        store.update_run(run_id, session_id=session_id, pid=client.process.pid if client.process else None)
        heartbeat_thread.start()
        prompt_text = prompt.read_text(encoding="utf-8")
        response = client.prompt(session_id, prompt_text)
        if permission_questions:
            question = "\n".join(dict.fromkeys(permission_questions))
            store.finish_run(run_id, "needs_user", summary=question)
            store.set_state(task.id, "needs_user", user_note=question)
            store.notify(f"{task.id}: ACP の操作許可が必要です: {question}", task_id=task.id, level="needs_user")
            write_notifications_file(store, cfg)
            return {"status": "needs_user", "task": task, "question": question}
        result = read_result(run_dir)
        status = str((result or {}).get("status", "")).lower()
        summary = str((result or {}).get("summary", ""))
        if status == "success":
            store.finish_run(run_id, "completed", summary=summary)
            store.set_state(task.id, "done", summary=summary)
            return {"status": "done", "task": task, "response": response, "summary": summary}
        if status == "needs_user":
            question = str((result or {}).get("user_question") or summary or "ユーザー判断が必要です")
            store.finish_run(run_id, "needs_user", summary=summary)
            store.set_state(task.id, "needs_user", user_note=question)
            store.notify(f"{task.id}: {question}", task_id=task.id, level="needs_user")
            write_notifications_file(store, cfg)
            return {"status": "needs_user", "task": task, "question": question}
        error = summary or "result.json が無いか success/needs_user ではありません"
        store.finish_run(run_id, "failed", error=error)
        retry = requeue_task_after_failure(store, cfg, task, error)
        return {"status": "failed", "task": task, "error": error, "response": response, **retry}
    except (TimeoutError, AcpError, OSError) as exc:
        error = str(exc)
        store.finish_run(run_id, "interrupted", error=error)
        retry = requeue_task_after_failure(store, cfg, task, error)
        write_handoff(store, handoff_path(cfg), reason=f"interrupted:{task.id}")
        return {"status": "interrupted", "task": task, "error": error, "handoff": handoff_path(cfg), **retry}
    finally:
        stop_heartbeat.set()
        client.close()
