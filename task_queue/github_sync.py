"""Optional GitHub issue synchronization using the `gh` CLI.

Issues are the durable user-facing record.  The scheduler only imports issues
that are explicitly labelled `devin-ready`; this is the human approval gate for
automatic execution.  Other open issues remain visible in GitHub but do not
enter the executable queue.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

from .models import Task
from .store import TaskStore


def _labels(issue: dict[str, Any]) -> set[str]:
    labels = set()
    for item in issue.get("labels") or []:
        if isinstance(item, dict):
            labels.add(str(item.get("name", "")))
        else:
            labels.add(str(item))
    return labels


def sync_repo(store: TaskStore, *, github_repo: str, local_repo: str) -> list[Task]:
    if not shutil.which("gh"):
        raise RuntimeError("gh CLI が見つかりません")
    raw = subprocess.check_output([
        "gh", "issue", "list", "--repo", github_repo, "--state", "open",
        "--json", "number,title,body,labels,createdAt,updatedAt,url", "--limit", "200",
    ], text=True, encoding="utf-8")
    imported: list[Task] = []
    for issue in json.loads(raw or "[]"):
        labels = _labels(issue)
        if "devin-skip" in labels or "devin-ready" not in labels:
            continue
        severity = "none"
        for candidate in ("blocker", "critical", "major", "minor"):
            if f"severity:{candidate}" in labels:
                severity = candidate
                break
        existing = store.by_github(github_repo, int(issue["number"]))
        if existing and existing.state in {"done", "cancelled", "running"}:
            continue
        task = Task(
            id=existing.id if existing else f"gh-{github_repo.replace('/', '-')}-{issue['number']}",
            title=str(issue["title"]),
            repo=local_repo,
            description=str(issue.get("body") or ""),
            origin="user",
            severity=severity,
            state="ready",
            priority=10 if "priority:low" in labels else (-10 if "priority:high" in labels else 0),
            execution_mode="attended",
            verification="GitHub Issue の完了条件に従って実装し、対応する検証/テストを実行する",
            acceptance=str(issue.get("url") or ""),
            source_ref=str(issue.get("url") or ""),
            github_repo=github_repo,
            github_number=int(issue["number"]),
            created_at=str(issue.get("createdAt") or ""),
            metadata={"urgent": "urgent" in labels or "priority:urgent" in labels},
        )
        if existing:
            task.attempts = existing.attempts
            task.max_attempts = existing.max_attempts
            task.state = existing.state if existing.state in {"ready", "inbox", "needs_user", "blocked", "deferred"} else "ready"
        task.validate()
        store.upsert_task(task)
        imported.append(task)
    return imported
