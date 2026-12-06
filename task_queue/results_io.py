"""Read and update each repository's sole authoritative RESULTS.md task ledger.

Any SQLite data is process-local and disposable; it is never read across runs.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import re

from .models import Task, lineage_metadata, utcnow
from .store import TaskStore

TAG_RE = re.compile(r"\[(origin|severity|mode|priority|urgent|github_repo|github_number):([^\]]+)\]")
NESTED_RE = re.compile(r"^\s+-\s*([^:：]+)[:：]\s*(.*)$")
RESULTS_STATES = {"inbox", "ready", "running", "needs_user", "blocked", "deferred", "done", "cancelled"}
MULTILINE_NESTED_KEYS = {"詳細", "details", "メモ", "memo", "検証"}
MANAGED_RUNTIME_KEYS = {
    "_runs", "_notifications", "_messages", "_github_reports", "_active_run_id",
    "_rate_limit_retry", "_devin_hook", "_lineage", "_own_completed",
    "_waiting_for_children",
}


def _clean_title(title: str) -> tuple[str, dict[str, str]]:
    meta: dict[str, str] = {}
    def repl(match: re.Match[str]) -> str:
        meta[match.group(1)] = match.group(2).strip()
        return ""
    cleaned = TAG_RE.sub(repl, title).strip()
    return re.sub(r"\s+", " ", cleaned), meta


def _inline_nested_value(text: str) -> str:
    return re.sub(r"\s*\n\s*", " / ", text.strip())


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


def _block_managed_json(block: list[str]) -> dict:
    for line in block[1:]:
        stripped = line.strip()
        if not stripped.startswith("- Devin管理:"):
            continue
        try:
            managed = json.loads(stripped.split(":", 1)[1].strip())
        except (ValueError, TypeError):
            continue
        if isinstance(managed, dict):
            return managed
    return {}


def _block_managed_id(block: list[str]) -> str:
    return str(_block_managed_json(block).get("id") or "")


def _run_freshness(entry: dict) -> str:
    return max(str(entry.get(key) or "") for key in ("finished_at", "heartbeat_at", "started_at"))


def _merge_entry_list(existing: list, incoming: list, id_key: str, *, by_freshness: bool) -> list:
    """Union two append-only runtime lists without dropping file-only entries.

    Per-entry conflicts prefer the fresher run record (or the incoming entry
    for non-run lists), so a stale in-memory projection cannot erase or roll
    back metadata that is already in the ledger.
    """
    incoming_by_id = {
        entry[id_key]: entry for entry in incoming
        if isinstance(entry, dict) and entry.get(id_key)
    }
    merged: list = []
    seen: set = set()
    for entry in existing:
        if not isinstance(entry, dict) or not entry.get(id_key):
            continue
        entry_id = entry[id_key]
        challenger = incoming_by_id.get(entry_id)
        if challenger is None:
            winner = entry
        elif by_freshness:
            winner = challenger if _run_freshness(challenger) >= _run_freshness(entry) else entry
        else:
            winner = challenger
        merged.append(winner)
        seen.add(entry_id)
    for entry in incoming:
        if isinstance(entry, dict) and entry.get(id_key) and entry[id_key] not in seen:
            merged.append(entry)
            seen.add(entry[id_key])
    return merged


def merge_runtime_metadata(existing: dict, incoming: dict) -> dict:
    """Protect append-only run/notification metadata when rewriting RESULTS.

    `incoming` is the metadata about to be written; `existing` is what the
    ledger block currently holds.  List keys are unioned by id and a missing
    `_active_run_id` is carried over, while scalar keys the queue explicitly
    manages (attempts, defer_until, `_rate_limit_retry`, ...) stay under the
    writer's control.
    """
    merged = dict(incoming)
    for key, id_key in (
        ("_runs", "run_id"),
        ("_notifications", "id"),
        ("_messages", "id"),
        ("_github_reports", "id"),
    ):
        old = existing.get(key)
        if isinstance(old, list) and old:
            new = incoming.get(key)
            merged[key] = _merge_entry_list(
                old, new if isinstance(new, list) else [], id_key,
                by_freshness=key == "_runs",
            )
    if "_active_run_id" not in merged and existing.get("_active_run_id"):
        merged["_active_run_id"] = existing["_active_run_id"]
    return merged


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
            if line.strip() and not line.startswith((" ", "\t")):
                close_block(index)
                start = None
                current = []
            else:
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
        created_at=task.created_at,
    )
    entry = [
        f"- [ ] {tags} {task.title}",
        f"  - 状況: {state or task.state}",
    ]
    lineage = lineage_metadata(task)
    if lineage["parent_id"]:
        entry.extend([
            f"  - 親課題: {lineage['parent_id']}",
            f"  - ルート課題: {lineage['root_id']}",
        ])
    entry.append(f"  - Devin管理: {json.dumps(managed, ensure_ascii=False, separators=(',', ':'))}")
    if task.description.strip():
        entry.extend(f"  - 詳細: {line}".rstrip() for line in task.description.splitlines())
    heading = lines.index("## 完了した課題")
    lines[heading:heading] = entry + [""]
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _archive_path(repo: str) -> Path:
    return Path(repo) / ".devin" / "RESULTS.archive.md"


def _archive_cell(value: object, *, empty: str = "記録なし") -> str:
    text = str(value or "").strip()
    if not text:
        return empty
    text = re.sub(r"\s*\n\s*", " / ", text)
    return text.replace("|", "\\|")


def _latest_finished_run(task: Task) -> dict:
    runs = [
        run for run in task.metadata.get("_runs", [])
        if isinstance(run, dict) and (run.get("finished_at") or run.get("status") in {"completed", "failed", "interrupted", "stalled"})
    ]
    if not runs:
        return {}
    return sorted(
        runs,
        key=lambda run: max(str(run.get(key) or "") for key in ("finished_at", "heartbeat_at", "started_at")),
    )[-1]


def _archive_related_files(task: Task, run: dict) -> str:
    result_path = str(run.get("result_path") or "")
    if result_path:
        try:
            data = json.loads(Path(result_path).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = {}
        if isinstance(data, dict):
            for key in ("files", "related_files", "changed_files"):
                value = data.get(key)
                if isinstance(value, list) and value:
                    return "、".join(str(item) for item in value)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return task.source_ref or str(run.get("result_path") or "")


def _split_completion_summary(summary: str) -> tuple[str, str]:
    text = summary.strip()
    if not text:
        return "", ""
    match = re.search(r"(?:^|\n)\s*検証[:：]\s*", text)
    if not match:
        return text, ""
    fix = text[:match.start()].strip()
    verification = text[match.end():].strip()
    if not fix and verification:
        fix = "完了"
    return fix, verification


def archive_completed_task(task: Task, *, state: str, summary: str = "") -> Path:
    """Record one completed task as a compact row in RESULTS.archive.md.

    The archive row is intentionally human-scannable: task name, state, main
    fix, verification, date, and related files.  Rows are keyed by task id so
    repeated queue syncs are idempotent instead of accreting duplicate history.
    """
    if state not in {"done", "cancelled"}:
        raise ValueError(f"only completed states can be archived: {state}")
    path = _archive_path(task.repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else "# RESULTS.archive — 完了課題アーカイブ\n"
    run = _latest_finished_run(task)
    effective_summary = summary.strip() or str(task.metadata.get("_summary") or run.get("summary") or "").strip()
    fix, verification = _split_completion_summary(effective_summary)
    if not verification and "検証:" in effective_summary:
        verification = effective_summary.split("検証:", 1)[1].strip()
    date = str(run.get("finished_at") or utcnow())
    row = "| {} | `{}` | {} | {} | {} | {} | {} |".format(
        _archive_cell(date),
        task.id,
        _archive_cell(task.title),
        _archive_cell(state),
        _archive_cell(fix, empty="完了"),
        _archive_cell(verification),
        _archive_cell(_archive_related_files(task, run)),
    )
    table_header = (
        "## 完了課題一覧\n\n"
        "| 日付 | 課題ID | 課題名 | 状態 | 主な修正 | 検証 | 関連ファイル |\n"
        "|---|---|---|---|---|---|---|"
    )
    if "## 完了課題一覧" not in text:
        text = text.rstrip() + "\n\n" + table_header + "\n"
    elif "| 日付 | 課題ID | 課題名 | 状態 | 主な修正 | 検証 | 関連ファイル |" not in text:
        text = text.rstrip() + "\n\n" + table_header + "\n"
    lines = [line for line in text.splitlines() if line.strip() != "現在記録なし。"]
    marker = f"| `{task.id}` |"
    replaced = False
    for index, line in enumerate(lines):
        if line.startswith("| ") and marker in line:
            lines[index] = row
            replaced = True
            break
    if not replaced:
        lines.append(row)
    text = "\n".join(lines).rstrip() + "\n"
    if "最終更新:" in text:
        text = re.sub(r"最終更新: [^\n]+", f"最終更新: {utcnow()} / 更新者: KASUGAI Devin queue", text, count=1)
    else:
        text = text.replace("# RESULTS.archive — 完了課題アーカイブ\n", f"# RESULTS.archive — 完了課題アーカイブ\n\n最終更新: {utcnow()} / 更新者: KASUGAI Devin queue\n", 1)
    path.write_text(text, encoding="utf-8")
    return path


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
    if completed:
        archive_completed_task(task, state=next_state, summary=summary)
    heading = "## 完了した課題" if completed else "## 未完了の課題"
    entry = original[:]
    if completed:
        entry = [
            line for line in entry
            if line.strip() and not re.match(r"^\s+-\s*(詳細|details|メモ|memo)[:：]", line)
        ]
        if not any(re.match(r"^\s+-\s*アーカイブ[:：]", line) for line in entry):
            entry.append("  - アーカイブ: .devin/RESULTS.archive.md")
    entry[0] = re.sub(r"^- \[[ xX]\]", "- [x]" if completed else "- [ ]", entry[0])
    entry = [line for line in entry if not re.match(r"^\s+-\s*(状況|status)[:：]", line)]
    entry.append(f"  - 状況: {next_state}")
    entry = [line for line in entry if not re.match(r"^\s+-\s*(親課題|ルート課題)[:：]", line)]
    lineage = lineage_metadata(task)
    if lineage["parent_id"]:
        entry.append(f"  - 親課題: {lineage['parent_id']}")
        entry.append(f"  - ルート課題: {lineage['root_id']}")
    if user_note.strip():
        entry = [line for line in entry if not re.match(r"^\s+-\s*ユーザー確認[:：]", line)]
        entry.append(f"  - ユーザー確認: {_inline_nested_value(user_note)}")
    if summary.strip():
        entry = [line for line in entry if not re.match(r"^\s+-\s*検証[:：]", line)]
        entry.append(f"  - 検証: {_inline_nested_value(summary)}")
    entry = [line for line in entry if not re.match(r"^\s+-\s*Devin管理[:：]", line)]
    incoming = {
        key: value for key, value in task.metadata.items()
        if key in MANAGED_RUNTIME_KEYS
    }
    active_run_id = str(incoming.get("_active_run_id") or "")
    if active_run_id:
        active_run = next(
            (
                run for run in incoming.get("_runs", [])
                if isinstance(run, dict) and run.get("run_id") == active_run_id
            ),
            {},
        )
        if active_run.get("status") != "running":
            incoming["_active_run_id"] = ""
    # Never let a stale in-memory projection erase run/notification history
    # that the ledger block currently holds (worker edits, racing processes).
    managed = merge_runtime_metadata(_block_managed_json(original), incoming)
    managed.update(
        id=task.id, attempts=task.attempts, max_attempts=task.max_attempts,
        last_error=task.last_error, defer_until=task.defer_until,
        created_at=task.created_at,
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


def record_github_report(task: Task, run_id: str, *, closed: bool = False) -> None:
    path = _results_path(task.repo)
    text = _ensure_results(path)
    lines = text.splitlines()
    block = _task_block(lines, task.title, task.repo, task.id)
    if not block:
        raise ValueError(f"RESULTS task not found for GitHub report: {task.title}")
    start, end, entry = block
    marker = f"run `{run_id}`"
    close_text = " / Issue close済" if closed else ""
    for index, line in enumerate(entry):
        if marker not in line or "GitHub報告" not in line:
            continue
        if closed and "Issue close済" not in line:
            entry[index] = line.replace("コメント送信済", "コメント送信済 / Issue close済", 1)
            lines[start:end] = entry
            path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        return
    entry.append(f"  - GitHub報告: コメント送信済{close_text} ({marker})")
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
        runs = managed.get("_runs", [])
        if not isinstance(runs, list):
            runs = []
        run_started = sorted(
            str(run.get("started_at", "")).strip()
            for run in runs
            if isinstance(run, dict) and str(run.get("started_at", "")).strip()
        )
        created_at = (
            str(nested.get("作成日時", managed.get("created_at", ""))).strip()
            or (run_started[0] if run_started else "")
            or utcnow()
        )
        managed_lineage = managed.get("_lineage", {})
        if not isinstance(managed_lineage, dict):
            managed_lineage = {}
        parent_id = str(managed_lineage.get("parent_id") or nested.get("親課題", "")).strip()
        root_id = str(managed_lineage.get("root_id") or nested.get("ルート課題", "") or parent_id).strip()
        try:
            lineage_depth = int(managed_lineage.get("depth", 1 if parent_id else 0))
        except (TypeError, ValueError):
            lineage_depth = 1 if parent_id else 0
        lineage_meta = {}
        if parent_id and parent_id != stable:
            lineage_meta = {"parent_id": parent_id, "root_id": root_id or parent_id, "depth": lineage_depth}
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
            created_at=created_at,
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
                        "_lineage", "_own_completed", "_waiting_for_children",
                    }
                },
                **({"_lineage": lineage_meta} if lineage_meta else {}),
            },
        ))
        current = None

    title_open = False
    for line in lines:
        if line.startswith("## "):
            if section in {"## 未完了の課題", "## 完了した課題"} and current:
                flush()
            section = line.strip()
            title_open = False
            continue
        if section not in {"## 未完了の課題", "## 完了した課題"}:
            continue
        if line.startswith("- [ ]"):
            flush()
            current = {"title": line[len("- [ ]"):].strip(), "checkbox_state": ""}
            title_open = True
        elif line.startswith("- [x]"):
            flush()
            current = {"title": line[len("- [x]"):].strip(), "checkbox_state": "done"}
            title_open = True
        elif current is not None:
            m = NESTED_RE.match(line)
            if m:
                key = m.group(1).strip()
                value = m.group(2).strip()
                if key in MULTILINE_NESTED_KEYS and current.get(key):
                    current[key] = str(current[key]) + "\n" + value
                else:
                    current[key] = value
                title_open = False
            elif not line.strip():
                title_open = False
            elif title_open:
                current["title"] = str(current["title"]) + " " + line.strip()
    flush()
    return tasks


def import_results(store: TaskStore, path: str | Path, repo: str) -> list[Task]:
    repo = store.register_repository(repo)
    imported = []
    for task in parse_results_md(path, repo):
        store.upsert_task(task)
        imported.append(task)
    store.reconcile_lineages()
    store.mark_repository_imported(repo)
    return imported
