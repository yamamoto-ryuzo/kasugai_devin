"""Prompt preparation, queue locking, and watchdog helpers."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any

from .cli_command import launcher_command
from .config import handoff_path, notifications_path, state_dir
from .models import lineage_root_id, utcnow
from .store import TaskStore
from .worker_control import task_worker_control_line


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


def build_worker_prompt(
    task,
    run_dir: Path,
    handoff: Path,
    conversation=None,
    *,
    run_id: str = "",
    launcher: str = "",
) -> str:
    result_json = run_dir / "result.json"
    result_md = run_dir / "result.md"
    conversation_lines = [
        f"- [{entry['created_at']}] {entry['speaker']} ({entry['kind']}): {entry['body']}"
        for entry in (conversation or [])
    ]
    conversation_text = "\n".join(conversation_lines) or "(保存済みの通知/返信はありません)"
    control_header = task_worker_control_line(task.id, run_id) + "\n\n" if run_id else ""
    root_id = lineage_root_id(task)
    child_task_example = (
        f'{launcher} add "新規課題タイトル" --repo "{task.repo}" --description "詳細" '
        f'--origin verification --severity major --parent-task-id {root_id}'
    )
    run_control = ""
    self_finish_step = ""
    if run_id:
        run_control = f"""
### このセッションの run 管理(必須)

- run_id: `{run_id}`
- このセッションは `{task.id}` の専用ワーカーです。`claim-next` で別課題を取得せず、この課題以外を処理しないでください。
- 作業の節目ごとに heartbeat を実行してください:
  `{launcher} heartbeat --run-id {run_id}`
- result ファイルと RESULTS 更新を終えたら、`verify-completion` skill(利用できない場合は同等の完了確認)で検証結果・RESULTS・queue 状態を照合し、`completion-check` が ok になることを確認してください:
  `{launcher} completion-check {run_id}`
- `completion-check` が失敗する間は `finish-run --status completed` が拒否されます。result JSON の summary/verification を修正してから再確認してください。
- 停止前に必ずこのセッション自身が run を閉じてください:
  - 完了: `{launcher} finish-run {run_id} --status completed --summary "実施内容と検証結果"`
  - 判断待ち: `{launcher} finish-run {run_id} --status needs_user --note "ユーザーへ確認したい内容"`
  - 失敗/中断: `{launcher} finish-run {run_id} --status failed --retry --error "原因"` (再試行不能なら `--retry` を外す)
- `needs_user` で閉じた場合は、ユーザーへ確認内容を簡潔に尋ねて待ってください。ユーザーが返答したら、続きを始める前に `{launcher} resume-task {task.id}` を実行し、返された新しい run_id で管理を再開してください。
"""
        self_finish_step = "8. 完了・判断待ち・失敗のいずれかで `finish-run` するまで応答を終えない。completed の場合は `completion-check` が ok になってから閉じる。result ファイルを書いただけで run を open のまま残さない。\n"
    return f"""{control_header}# KASUGAI Devin 課題実行依頼

あなたは1課題専任ワーカーです。会話全体ではなく、この課題だけを処理してください。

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
2. 作業はこの課題に限定する。新規課題・回帰を見つけたら今の課題に混ぜず、ルート親課題 `{root_id}` の子課題として対象リポジトリの `.devin/RESULTS.md` に追加する。CLI例: `{child_task_example}`
3. 実装/修正だけでなく、可能な範囲で検証(テスト・ビルド・動作確認)を行い、実行したコマンドと結果を記録する。
4. 人の判断が必要な場合は推測で進めず、判断材料と選択肢を整理して `status` を `needs_user` にする。
5. 完了/失敗/判断待ちにかかわらず、最後に以下2ファイルを必ず書く。
   - `{result_json}` : JSON で `{{"status":"success|failed|needs_user","summary":"...","verification":"実行した検証コマンドと結果","files":["変更した関連ファイル"],"user_question":"..."}}`
   - `{result_md}` : 人間向けの短い結果報告
6. 対象リポジトリの `.devin/RESULTS.md` も従来スキルの約束に従って更新する。更新時は `- Devin管理:` 行を一字一句も変更・削除・再生成せず、対象課題ブロック内の最小差分に限定する。
7. push・release・破壊的操作は明示的に指示されていない限り行わない。
{self_finish_step}
## run 制御
{run_control or '(親オーケストレーターが run を閉じます。ワーカーは result ファイルと RESULTS 更新に専念してください。)'}

## オーケストレーション状態
{handoff}
"""


def prepare_prompt(task, cfg: dict[str, Any], conversation=None, *, run_id: str = "") -> tuple[Path, Path, Path]:
    run_dir = state_dir(cfg) / "runs" / f"{task.id}-{int(time.time())}"
    run_dir.mkdir(parents=True, exist_ok=True)
    handoff = handoff_path(cfg)
    prompt = run_dir / "prompt.md"
    prompt.write_text(
        build_worker_prompt(
            task,
            run_dir,
            handoff,
            conversation=conversation,
            run_id=run_id,
            launcher=launcher_command(cfg),
        ),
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
