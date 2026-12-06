"""Stage approved GitHub issues in the target repository's RESULTS.md.

The local repository ledger and queue rules remain authoritative. GitHub is an
external issue/result record and never inserts work directly into SQLite.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import Task
from .results_io import import_results, record_github_report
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
    results_path = Path(local_repo) / ".devin" / "RESULTS.md"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    text = results_path.read_text(encoding="utf-8") if results_path.exists() else (
        "# RESULTS\n\n## 未完了の課題\n\n## 完了した課題\n"
    )
    if "## 未完了の課題" not in text:
        text = text.rstrip() + "\n\n## 未完了の課題\n\n## 完了した課題\n"
    additions: list[str] = []
    for issue in json.loads(raw or "[]"):
        labels = _labels(issue)
        if "devin-skip" in labels or "devin-ready" not in labels:
            continue
        number = int(issue["number"])
        if store.by_github(github_repo, number):
            continue
        marker = f"[github_repo:{github_repo}] [github_number:{number}]"
        if marker in text:
            continue
        severity = "none"
        for candidate in ("blocker", "critical", "major", "minor"):
            if f"severity:{candidate}" in labels:
                severity = candidate
                break
        title = str(issue["title"]).replace("\r", " ").replace("\n", " ")
        url = str(issue.get("url") or "")
        body = str(issue.get("body") or "").replace("\r", " ").replace("\n", " ")
        priority = 10 if "priority:low" in labels else (-10 if "priority:high" in labels else 0)
        tags = f"[priority:{priority}]"
        if "urgent" in labels or "priority:urgent" in labels:
            tags += " [urgent:true]"
        additions.append(
            f"- [ ] [origin:user] [severity:{severity}] {tags} {marker} {title}\n"
            f"  - 状況: GitHub Issue から取込\n"
            f"  - メモ: {url}\n"
            f"  - 詳細: {body}"
        )
    if not additions:
        return []
    block = "\n".join(additions) + "\n"
    completed = "## 完了した課題"
    if completed in text:
        text = text.replace(completed, block + "\n" + completed, 1)
    else:
        text = text.rstrip() + "\n\n" + block
    results_path.write_text(text, encoding="utf-8")
    tasks = import_results(store, results_path, local_repo)
    return [
        task for task in tasks
        if task.github_repo == github_repo and task.github_number is not None
    ]


def report_completed_result(store: TaskStore, task_id: str) -> dict[str, str | bool]:
    """Post the detailed completion result and close the corresponding issue."""
    task = store.get(task_id)
    if not task:
        raise KeyError(task_id)
    if task.state != "done":
        raise ValueError("RESULTS.md で完了した課題だけを報告できます")
    if not task.github_repo or task.github_number is None:
        raise ValueError("課題に GitHub repo/issue の対応情報がありません")
    if not shutil.which("gh"):
        raise RuntimeError("gh CLI が見つかりません")

    row = store.latest_completed_run(task_id)
    summary = str(row["summary"] if row else "").strip()
    if not summary:
        raise ValueError("GitHub へ報告する完了要約がありません")
    marker = f"<!-- kasugai-devin-result:{row['run_id']} -->"
    raw = subprocess.check_output(
        [
            "gh", "issue", "view", str(task.github_number),
            "--repo", task.github_repo, "--json", "comments,state",
        ],
        text=True,
        encoding="utf-8",
    )
    issue = json.loads(raw or "{}")
    comments = issue.get("comments") or []
    already_reported = any(
        marker in str(comment.get("body", ""))
        for comment in comments
        if isinstance(comment, dict)
    )
    body = "\n".join(
        [
            "## KASUGAI Devin 完了結果",
            "",
            summary,
            "",
            "ローカルの対象リポジトリ `.devin/RESULTS.md` で完了・検証を記録しました。",
            marker,
        ]
    )
    close_body = "\n".join(
        [
            "## KASUGAI Devin 完了確認",
            "",
            summary,
            "",
            "上記の完了報告どおり修正・検証が完了したため、この Issue を close します。",
            marker,
        ]
    )
    reported = False
    if not already_reported:
        subprocess.check_call(
            [
                "gh", "issue", "comment", str(task.github_number),
                "--repo", task.github_repo, "--body", body,
            ]
        )
        reported = True

    closed = False
    if str(issue.get("state") or "").upper() != "CLOSED":
        subprocess.check_call(
            [
                "gh", "issue", "close", str(task.github_number),
                "--repo", task.github_repo, "--comment", close_body,
            ]
        )
        closed = True

    record_github_report(task, str(row["run_id"]), closed=True)
    result: dict[str, str | bool] = {
        "reported": reported,
        "closed": closed,
        "issue": f"{task.github_repo}#{task.github_number}",
    }
    if already_reported:
        result["reason"] = "already_reported"
    return result
