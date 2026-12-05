"""Import and export the human-readable RESULTS.md compatibility view.

RESULTS.md remains the handoff ledger used by the existing skills.  The queue
can import unchecked items and can export a compact mirror.  Machine state is
still SQLite; this module is an adapter, not the primary database.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import re

from .models import Task
from .store import TaskStore

TAG_RE = re.compile(r"\[(origin|severity|mode|priority|urgent|github_repo|github_number):([^\]]+)\]")
NESTED_RE = re.compile(r"^\s+-\s*([^:：]+)[:：]\s*(.*)$")


def _clean_title(title: str) -> tuple[str, dict[str, str]]:
    meta: dict[str, str] = {}
    def repl(match: re.Match[str]) -> str:
        meta[match.group(1)] = match.group(2).strip()
        return ""
    cleaned = TAG_RE.sub(repl, title).strip()
    return re.sub(r"\s+", " ", cleaned), meta


def parse_results_md(path: str | Path, repo: str) -> list[Task]:
    """Parse unchecked items in the `未完了の課題` section.

    Supported optional tags in a title:
      `[origin:user] [severity:blocker] [mode:attended] [priority:5]`
    Nested `- origin: user` / `- severity: major` lines are also recognized.
    """
    path = Path(path)
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    in_open = False
    tasks: list[Task] = []
    current: dict[str, object] | None = None

    def flush() -> None:
        nonlocal current
        if not current:
            return
        title = str(current.pop("title"))
        nested = dict(current)
        title, tags = _clean_title(title)
        origin = str(nested.get("origin", tags.get("origin", "verification"))).strip() or "verification"
        severity = str(nested.get("severity", tags.get("severity", "major" if origin == "verification" else "none"))).strip()
        mode = str(nested.get("mode", tags.get("mode", "attended"))).strip()
        try:
            priority = int(str(nested.get("priority", tags.get("priority", "0"))).strip())
        except ValueError:
            priority = 0
        memo = str(nested.get("メモ", nested.get("memo", "")))
        status = str(nested.get("状況", nested.get("status", "")))
        details = str(nested.get("詳細", nested.get("details", "")))
        github_repo = tags.get("github_repo", "")
        try:
            github_number = int(tags["github_number"]) if "github_number" in tags else None
        except ValueError:
            github_number = None
        source = f"{path}: {title}"
        digest = hashlib.sha256(f"{repo}\0{title}".encode("utf-8")).hexdigest()[:12]
        stable = (
            f"gh-{github_repo.replace('/', '-')}-{github_number}"
            if github_repo and github_number is not None else f"results-{digest}"
        )
        tasks.append(Task(
            id=stable or f"results-{abs(hash(title)) & 0xffffffff:x}",
            title=title,
            repo=repo,
            description="\n".join(
                line for line in (
                    f"状況: {status}" if status else "",
                    f"メモ: {memo}" if memo else "",
                    f"詳細: {details}" if details else "",
                ) if line
            ),
            origin=origin if origin in {"user", "verification", "system"} else "verification",
            severity=severity if severity in {"none", "blocker", "critical", "major", "minor"} else "major",
            state="ready",
            priority=priority,
            execution_mode=mode if mode in {"attended", "unattended", "cloud", "manual"} else "attended",
            source_ref=source,
            github_repo=github_repo,
            github_number=github_number,
            metadata={"urgent": tags.get("urgent", "").lower() == "true"},
        ))
        current = None

    for line in lines:
        if line.startswith("## "):
            if in_open and current:
                flush()
            in_open = line.strip() == "## 未完了の課題"
            continue
        if not in_open:
            continue
        if line.startswith("- [ ]"):
            flush()
            current = {"title": line[len("- [ ]"):].strip()}
        elif line.startswith("- [x]"):
            flush()
        elif current is not None:
            m = NESTED_RE.match(line)
            if m:
                current[m.group(1).strip()] = m.group(2).strip()
            elif line.strip():
                current["title"] = str(current["title"]) + " " + line.strip()
    flush()
    return tasks


def import_results(store: TaskStore, path: str | Path, repo: str) -> list[Task]:
    repo = store.register_repository(repo)
    imported = []
    for task in parse_results_md(path, repo):
        existing = store.get(task.id)
        if existing and existing.state in {"done", "cancelled", "running"}:
            continue
        if existing:
            task.attempts = existing.attempts
            task.created_at = existing.created_at
            task.state = existing.state
            task.user_note = existing.user_note
            task.last_error = existing.last_error
        store.upsert_task(task)
        imported.append(task)
    store.mark_repository_imported(repo)
    return imported


def export_results_md(store: TaskStore, repo: str, path: str | Path) -> None:
    """Write a compact RESULTS.md mirror for the existing skills/handoff."""
    open_states = ["inbox", "ready", "running", "needs_user", "blocked", "deferred"]
    open_tasks = sorted(store.list_tasks(states=open_states, repo=repo), key=lambda t: (t.state, t.created_at))
    done_tasks = sorted(store.list_tasks(states=["done"], repo=repo), key=lambda t: t.updated_at, reverse=True)[:50]
    lines = [
        "# RESULTS — 修正課題の引き継ぎ",
        "",
        "このファイルは kasugai_devin の SQLite キューから生成された互換ビューです。",
        "直接編集せず、通常は `python -m task_queue ...` で更新してください。",
        "",
        "## 未完了の課題",
    ]
    for t in open_tasks:
        tags = f"[origin:{t.origin}] [severity:{t.severity}] [mode:{t.execution_mode}]"
        lines.append(f"- [ ] {tags} {t.title}")
        lines.append(f"  - 状況: {t.state}")
        if t.description:
            lines.append(f"  - メモ: {t.description.replace(chr(10), ' / ')}")
        if t.user_note:
            lines.append(f"  - ユーザー確認: {t.user_note}")
        if t.last_error:
            lines.append(f"  - 直近エラー: {t.last_error}")
    lines += ["", "## 完了した課題"]
    for t in done_tasks:
        lines.append(f"- [x] {t.title} — 検証: {t.verification or '記録参照'} ({t.updated_at})")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
