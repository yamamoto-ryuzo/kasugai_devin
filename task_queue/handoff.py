"""Generate a compact orchestration handoff for a fresh main-AI session."""
from __future__ import annotations

from pathlib import Path

from .models import Task, lineage_root_id, priority_rank, utcnow
from .scheduler import eligible_tasks, queue_summary
from .store import TaskStore


def _task_line(t: Task) -> str:
    bits = [f"origin={t.origin}", f"severity={t.severity}", f"state={t.state}", f"repo={t.repo}"]
    root_id = lineage_root_id(t)
    if root_id != t.id:
        bits.append(f"root={root_id}")
    return f"- `{t.id}` {t.title} ({', '.join(bits)})"


def build_handoff(store: TaskStore, *, reason: str = "manual") -> str:
    summary = queue_summary(store)
    ready = eligible_tasks(store)[:20]
    running = store.list_tasks(states=["running"])
    needs_user = sorted(store.list_tasks(states=["needs_user"]), key=lambda t: (priority_rank(t), t.priority, t.created_at))
    blocked = store.list_tasks(states=["blocked"])[:10]
    scheduled_retries = [
        task for task in store.list_tasks(states=["ready"])
        if task.defer_until or task.metadata.get("_rate_limit_retry")
    ]
    completed = []
    for task in store.list_tasks(states=["done"]):
        for run in task.metadata.get("_runs", []):
            if run.get("status") == "completed":
                completed.append({
                    "id": task.id, "title": task.title,
                    "run_id": run.get("run_id", ""),
                    "finished_at": run.get("finished_at", ""),
                    "summary": run.get("summary", ""),
                })
    completed.sort(key=lambda row: row["finished_at"], reverse=True)
    completed = completed[:5]
    lines = [
        "# KASUGAI Devin オーケストレーション引き継ぎ",
        "",
        f"生成時刻: {utcnow()} / 理由: {reason}",
        "",
        "このファイルは、メイン AI のコンテキスト超過・セッション停止・手動クリア後に、",
        "新しいメイン AI セッションへオーケストレーション状態を引き継ぐための正本ビューです。",
        "各 repo の `.devin/RESULTS.md` が課題・状態・完了・run履歴の唯一の正本です。scheduler cacheはメモリ内で毎回再構成します。",
        "",
        "## 新しいメイン AI への最初の指示",
        "",
        "1. このファイルと、対象リポジトリの `AGENTS.md` / `.devin/RESULTS.md` / `.devin/RESULTS.archive.md` を読む。",
        "2. 既存スキル `run-next-task` を使い、下記『次に実行すべき課題』の先頭だけを処理する。親セッションは queue 管理に専念し、調査/実装/検証は `claim-next --parent-task-id <root> --launch-worker` で起動する1課題専用 worker session へ分離する。",
        "3. RESULTS を直接更新し、CLIで状態を再読込する。GitHub 対応課題は完了後 `report-github-result` で詳細な結果報告と Issue close を行う。完了課題は `.devin/RESULTS.archive.md` へ表形式で簡素化して記録し、RESULTS.md は未完了中心に保つ。",
        "4. 人の判断が必要な場合は課題を `needs_user` にし、通知して次の課題へ進める。",
        "5. 長い作業ログはここへ貼らず、ログファイルパスだけを残す。親コンテキストが肥大したら課題境界で run を閉じ、`python -m task_queue handoff --reason context-rotation` を実行して新しい親セッションへ手動再開する。",
        "",
        "## キュー概要",
        "",
        " | ".join(f"{k}={v}" for k, v in summary.items()),
        "",
        "## 実行中または中断可能性のある課題",
        "",
    ]
    if running:
        for t in running:
            lines.append(_task_line(t))
            if t.last_error:
                lines.append(f"  - 直近エラー: {t.last_error}")
    else:
        lines.append("- なし")
    lines += ["", "## 次に実行すべき課題(優先順位順)"]
    if ready:
        for i, t in enumerate(ready, 1):
            lines.append(f"{i}. `{t.id}` {t.title}")
            lines.append(f"   - repo: `{t.repo}` / origin: {t.origin} / severity: {t.severity} / mode: {t.execution_mode}")
            root_id = lineage_root_id(t)
            if root_id != t.id:
                lines.append(f"   - 親課題 scope: `{root_id}` (`claim-next --parent-task-id {root_id}`)")
            if t.description:
                lines.append(f"   - 概要: {t.description[:400].replace(chr(10), ' / ')}")
            if t.verification:
                lines.append(f"   - 検証: {t.verification[:300]}")
    else:
        lines.append("- 実行可能な課題はありません")
    lines += ["", "## rate-limit 再開待ち"]
    if scheduled_retries:
        for task in scheduled_retries:
            retry = task.metadata.get("_rate_limit_retry") or {}
            lines.append(f"- `{task.id}` {task.title} — {task.defer_until or retry.get('retry_at', '時刻不明')} まで候補から除外")
            if retry:
                lines.append(f"  - 提供者待機: {retry.get('wait_seconds', '?')}秒 + 予備 {retry.get('buffer_seconds', 600)}秒")
    else:
        lines.append("- なし")
    lines += ["", "## ユーザー判断待ち(自動実行から除外中)"]
    if needs_user:
        for t in needs_user:
            lines.append(_task_line(t))
            lines.append(f"  - 確認事項: {t.user_note or t.last_error or '詳細は RESULTS.md'}")
    else:
        lines.append("- なし")
    lines += ["", "## ブロック中"]
    if blocked:
        for t in blocked:
            lines.append(_task_line(t))
            if t.last_error:
                lines.append(f"  - blocker: {t.last_error}")
    else:
        lines.append("- なし")
    lines += ["", "## 直近の完了"]
    if completed:
        for row in completed:
            lines.append(f"- `{row['id']}` {row['title']} — {row['summary'] or '完了'} ({row['finished_at']})")
    else:
        lines.append("- なし")
    lines += [
        "",
        "## オーケストレーターの制約",
        "",
        "- 同時に実行する課題は 1 件だけ。並列実行しない。",
        "- ユーザー入力課題は検証派生課題より先。検証派生課題は blocker > critical > major > minor。",
        "- `needs_user` は優先順位を後退させた状態であり、破棄ではない。回答後に `ready` へ戻す。",
        "- 1 課題の自動再試行は最大 `max_attempts` 回。同じ失敗の無限ループを禁止。",
        "- 破壊操作・push・リリース・パッケージ更新はタスクに明示がある場合のみ。",
    ]
    return "\n".join(lines) + "\n"


def write_handoff(store: TaskStore, path: str | Path, *, reason: str = "manual") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_handoff(store, reason=reason), encoding="utf-8")
    return path
