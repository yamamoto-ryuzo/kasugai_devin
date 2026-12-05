"""Read and update each repository's sole authoritative RESULTS.md task ledger.

Any SQLite data is process-local and disposable; it is never read across runs.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import re

from .models import Task
from .store import TaskStore

TAG_RE = re.compile(r"\[(origin|severity|mode|priority|urgent|github_repo|github_number):([^\]]+)\]")
NESTED_RE = re.compile(r"^\s+-\s*([^:：]+)[:：]\s*(.*)$")
RESULTS_STATES = {"inbox", "ready", "running", "needs_user", "blocked", "deferred", "done", "cancelled"}
MANAGED_RUNTIME_KEYS = {
    "_runs", "_notifications", "_messages", "_github_reports", "_active_run_id",
    "_rate_limit_retry", "_devin_hook",
}


def _clean_title(title: str) -> tuple[str, dict[str, str]]:
    meta: dict[str, str] = {}
    def repl(match: re.Match[str]) -> str:
        meta[match.group(1)] = match.group(2).strip()
        return ""
    cleaned = TAG_RE.sub(repl, title).strip()
    return re.sub(r"\s+", " ", cleaned), meta


def _results_path(repo: str) -> Path:
    return Path(repo) / ".devin" / "RESULTS.md"


def _ensure_results(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if "## 未完了の課題" not in text:
        text = text.rstrip() + ("\n\n" if text.strip() else "") + "## 未完了の課題\n"
    if "## 完了した課題" not in text:
        text = text.rstrip() + "\n\n## 完了した課題\n"
    return text


def _block_managed_id(block: list[str]) -> str:
    for line in block[1:]:
        stripped = line.strip()
        if not stripped.startswith("- Devin管理:"):
            continue
        try:
            managed = json.loads(stripped.split(":", 1)[1].strip())
        except (ValueError, TypeError):
            continue
        if isinstance(managed, dict):
            return str(managed.get("id") or "")
    return ""


def _task_block(
    lines: list[str], title: str, repo: str, task_id: str | None = None
) -> tuple[int, int, list[str]] | None:
    candidates: list[tuple[int, int, list[str]]] = []
    in_section = False
    start: int | None = None
    current: list[str] = []

    def close_block(end: int) -> None:
        if start is not None and parse_results_md_block(current, repo) == title:
            candidates.append((start, end, current[:]))

    for index in range(len(lines) + 1):
        line = lines[index] if index < len(lines) else ""
        if line.startswith("## "):
            close_block(index)
            start = None
            current = []
            in_section = line.strip() in {"## 未完了の課題", "## 完了した課題"}
            continue
        if not in_section:
            continue
        if line.startswith(("- [ ]", "- [x]")):
            close_block(index)
            start = index
            current = [line]
        elif start is not None and index < len(lines):
            current.append(line)
    close_block(len(lines))

    if not task_id:
        return candidates[0] if candidates else None
    for candidate in candidates:
        if _block_managed_id(candidate[2]) == task_id:
            return candidate
    # RESULTS entries written before the Devin管理 line existed have no stable
    # id.  They can still be adopted by title, but an entry with a different id
    # must never absorb another same-titled task.
    for candidate in candidates:
        if not _block_managed_id(candidate[2]):
            return candidate
    return None


def parse_results_md_block(lines: list[str], repo: str) -> str | None:
    if not lines:
        return None
    raw = lines[0][5:].strip()
    title, _ = _clean_title(raw)
    return title or None


def results_task_id(repo: str, title: str, github_repo: str = "", github_number: int | None = None) -> str:
    if github_repo and github_number is not None:
        return f"gh-{github_repo.replace('/', '-')}-{github_number}"
    digest = hashlib.sha256(f"{repo}\0{title}".encode("utf-8")).hexdigest()[:12]
    return f"results-{digest}"


def append_task_to_results(task: Task, *, state: str | None = None) -> None:
    """Persist a new task in its repository ledger before queue projection."""
    path = _results_path(task.repo)
    text = _ensure_results(path)
    lines = text.splitlines()
    if _task_block(lines, task.title, task.repo, task.id):
        return
    tags = f"[origin:{task.origin}] [severity:{task.severity}] [priority:{task.priority}]"
    if task.metadata.get("urgent"):
        tags += " [urgent:true]"
    if task.github_repo and task.github_number is not None:
        tags += f" [github_repo:{task.github_repo}] [github_number:{task.github_number}]"
    managed = {
        key: value for key, value in task.metadata.items()
        if key in MANAGED_RUNTIME_KEYS
    }
    managed.update(
        id=task.id, attempts=task.attempts, max_attempts=task.max_attempts,
        last_error=task.last_error, defer_until=task.defer_until,
    )
    entry = [
        f"- [ ] {tags} {task.title}",
        f"  - 状況: {state or task.state}",
        f"  - Devin管理: {json.dumps(managed, ensure_ascii=False, separators=(',', ':'))}",
    ]
    if task.description.strip():
        entry.extend(f"  - 詳細: {line}" for line in task.description.splitlines())
    heading = lines.index("## 完了した課題")
    lines[heading:heading] = entry + [""]
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def sync_task_to_results(
    task: Task, *, state: str | None = None, summary: str = "", user_note: str = ""
) -> None:
    """Write an authoritative queue state back to the repository's RESULTS ledger."""
    path = _results_path(task.repo)
    text = _ensure_results(path)
    lines = text.splitlines()
    block = _task_block(lines, task.title, task.repo, task.id)
    if not block:
        append_task_to_results(task, state=state)
        text = _ensure_results(path)
        lines = text.splitlines()
        block = _task_block(lines, task.title, task.repo, task.id)
    if not block:
        raise ValueError(f"RESULTS task not found after append: {task.title}")
    start, end, original = block
    next_state = state or task.state
    completed = next_state in {"done", "cancelled"}
    heading = "## 完了した課題" if completed else "## 未完了の課題"
    entry = original[:]
    entry[0] = re.sub(r"^- \[[ xX]\]", "- [x]" if completed else "- [ ]", entry[0])
    entry = [line for line in entry if not re.match(r"^\s+-\s*(状況|status)[:：]", line)]
    entry.append(f"  - 状況: {next_state}")
    if user_note.strip():
        entry = [line for line in entry if not re.match(r"^\s+-\s*ユーザー確認[:：]", line)]
        entry.append(f"  - ユーザー確認: {user_note.strip()}")
    if summary.strip():
        entry = [line for line in entry if not re.match(r"^\s+-\s*検証[:：]", line)]
        entry.append(f"  - 検証: {summary.strip()}")
    entry = [line for line in entry if not re.match(r"^\s+-\s*Devin管理[:：]", line)]
    managed = {
        key: value for key, value in task.metadata.items()
        if key in MANAGED_RUNTIME_KEYS
    }
    managed.update(
        id=task.id, attempts=task.attempts, max_attempts=task.max_attempts,
        last_error=task.last_error, defer_until=task.defer_until,
    )
    entry.append(
        f"  - Devin管理: {json.dumps(managed, ensure_ascii=False, separators=(',', ':'))}"
    )
    lines[start:end] = []
    heading_index = lines.index(heading) if heading in lines else len(lines)
    if heading not in lines:
        lines.extend(["", heading])
        heading_index = len(lines) - 1
    lines[heading_index + 1:heading_index + 1] = entry + [""]
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def record_github_report(task: Task, run_id: str) -> None:
    path = _results_path(task.repo)
    text = _ensure_results(path)
    lines = text.splitlines()
    block = _task_block(lines, task.title, task.repo, task.id)
    if not block:
        raise ValueError(f"RESULTS task not found for GitHub report: {task.title}")
    start, end, entry = block
    marker = f"run `{run_id}`"
    if any(marker in line and "GitHub報告" in line for line in entry):
        return
    entry.append(f"  - GitHub報告: コメント送信済 ({marker})")
    lines[start:end] = entry
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def parse_results_md(path: str | Path, repo: str) -> list[Task]:
    """Parse open and completed tasks from a repository's RESULTS ledger.

    Supported optional tags in a title:
      `[origin:user] [severity:blocker] [mode:attended] [priority:5]`
    Nested `- origin: user` / `- severity: major` lines are also recognized.
    """
    path = Path(path)
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    section = ""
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
        status = str(nested.get("状況", nested.get("status", ""))).strip()
        try:
            managed = json.loads(str(nested.get("Devin管理", "{}")))
            if not isinstance(managed, dict):
                managed = {}
        except (ValueError, TypeError):
            managed = {}
        checkbox_state = str(current.get("checkbox_state", ""))
        source_state = status if status in RESULTS_STATES else ("done" if checkbox_state == "done" else "")
        task_state = source_state or "ready"
        status_note = status if status not in RESULTS_STATES else ""
        details = str(nested.get("詳細", nested.get("details", "")))
        github_repo = tags.get("github_repo", "")
        try:
            github_number = int(tags["github_number"]) if "github_number" in tags else None
        except ValueError:
            github_number = None
        source = f"{path}: {title}"
        stable = str(managed.get("id") or results_task_id(repo, title, github_repo, github_number))
        tasks.append(Task(
            id=stable or f"results-{abs(hash(title)) & 0xffffffff:x}",
            title=title,
            repo=repo,
            description="\n".join(
                line for line in (
                    f"状況: {status_note}" if status_note else "",
                    f"メモ: {memo}" if memo else "",
                    f"詳細: {details}" if details else "",
                ) if line
            ),
            origin=origin if origin in {"user", "verification", "system"} else "verification",
            severity=severity if severity in {"none", "blocker", "critical", "major", "minor"} else "major",
            state=task_state,
            priority=priority,
            execution_mode=mode if mode in {"attended", "unattended", "cloud", "manual"} else "attended",
            source_ref=source,
            github_repo=github_repo,
            github_number=github_number,
            user_note=str(nested.get("ユーザー確認", "")),
            defer_until=str(nested.get("再開時刻", managed.get("defer_until", ""))),
            attempts=int(str(nested.get("試行回数", managed.get("attempts", 0))) or 0),
            max_attempts=int(str(nested.get("最大試行回数", managed.get("max_attempts", 2))) or 2),
            last_error=str(nested.get("最終エラー", managed.get("last_error", ""))),
            metadata={
                "urgent": tags.get("urgent", "").lower() == "true",
                "_results_state": source_state,
                "_summary": str(nested.get("検証", "")),
                **{
                    key: value for key, value in managed.items()
                    if key in {
                        "_runs", "_notifications", "_messages", "_github_reports",
                        "_active_run_id", "_summary", "_rate_limit_retry", "_devin_hook",
                    }
                },
            },
        ))
        current = None

    for line in lines:
        if line.startswith("## "):
            if section in {"## 未完了の課題", "## 完了した課題"} and current:
                flush()
            section = line.strip()
            continue
        if section not in {"## 未完了の課題", "## 完了した課題"}:
            continue
        if line.startswith("- [ ]"):
            flush()
            current = {"title": line[len("- [ ]"):].strip(), "checkbox_state": ""}
        elif line.startswith("- [x]"):
            flush()
            current = {"title": line[len("- [x]"):].strip(), "checkbox_state": "done"}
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
        store.upsert_task(task)
        imported.append(task)
    store.mark_repository_imported(repo)
    return imported
