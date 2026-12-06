"""KASUGAI Devin task queue domain model.

The queue is deliberately small and explicit.  The AI is never trusted to
choose the next task ad hoc: this module defines the deterministic ordering.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from typing import Any

TASK_STATES = {
    "inbox",       # captured but not approved/ready
    "ready",       # executable by the orchestrator
    "running",     # currently leased to a worker
    "needs_user",  # human decision required; temporarily out of the automatic queue
    "blocked",     # cannot proceed for a non-user reason
    "deferred",    # intentionally postponed
    "done",
    "cancelled",
}

ORIGINS = {"user", "verification", "system"}
SEVERITIES = {"none", "blocker", "critical", "major", "minor"}
EXECUTION_MODES = {"attended", "unattended", "cloud", "manual"}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except Exception:
        return default


@dataclass(slots=True)
class Task:
    id: str
    title: str
    repo: str
    description: str = ""
    origin: str = "user"
    severity: str = "none"
    state: str = "inbox"
    priority: int = 0
    execution_mode: str = "attended"
    depends_on: list[str] = field(default_factory=list)
    required_resources: list[str] = field(default_factory=list)
    verification: str = ""
    acceptance: str = ""
    source_ref: str = ""
    github_repo: str = ""
    github_number: int | None = None
    attempts: int = 0
    max_attempts: int = 2
    created_at: str = field(default_factory=utcnow)
    updated_at: str = field(default_factory=utcnow)
    defer_until: str = ""
    user_note: str = ""
    last_error: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.origin not in ORIGINS:
            raise ValueError(f"invalid origin: {self.origin}")
        if self.severity not in SEVERITIES:
            raise ValueError(f"invalid severity: {self.severity}")
        if self.state not in TASK_STATES:
            raise ValueError(f"invalid state: {self.state}")
        if self.execution_mode not in EXECUTION_MODES:
            raise ValueError(f"invalid execution_mode: {self.execution_mode}")

    @classmethod
    def from_row(cls, row: Any) -> "Task":
        keys = row.keys() if hasattr(row, "keys") else []
        data = {k: row[k] for k in keys}
        data["depends_on"] = loads(data.get("depends_on"), [])
        data["required_resources"] = loads(data.get("required_resources"), [])
        data["metadata"] = loads(data.get("metadata"), {})
        return cls(**data)

    def to_params(self) -> dict[str, Any]:
        self.validate()
        return {
            "id": self.id,
            "title": self.title,
            "repo": self.repo,
            "description": self.description,
            "origin": self.origin,
            "severity": self.severity,
            "state": self.state,
            "priority": self.priority,
            "execution_mode": self.execution_mode,
            "depends_on": dumps(self.depends_on),
            "required_resources": dumps(self.required_resources),
            "verification": self.verification,
            "acceptance": self.acceptance,
            "source_ref": self.source_ref,
            "github_repo": self.github_repo,
            "github_number": self.github_number,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "defer_until": self.defer_until,
            "user_note": self.user_note,
            "last_error": self.last_error,
            "metadata": dumps(self.metadata),
        }


def lineage_metadata(task: Task) -> dict[str, Any]:
    """Return normalized parent/root metadata for a task.

    KASUGAI uses a flat lineage: tasks derived from another child are attached
    to the same root parent, so `parent_id` and `root_id` are normally the
    same for every child.  Missing metadata means the task itself is a root.
    """
    raw = task.metadata.get("_lineage", {})
    if not isinstance(raw, dict):
        raw = {}
    parent_id = str(raw.get("parent_id") or "")
    root_id = str(raw.get("root_id") or parent_id or task.id)
    try:
        depth = int(raw.get("depth", 1 if parent_id else 0))
    except (TypeError, ValueError):
        depth = 1 if parent_id else 0
    return {"parent_id": parent_id, "root_id": root_id, "depth": depth}


def set_lineage_metadata(task: Task, root_id: str) -> None:
    """Attach `task` as a direct child of the root parent `root_id`."""
    if not root_id:
        raise ValueError("lineage root_id must not be empty")
    if task.id == root_id:
        raise ValueError("a task cannot be its own parent")
    task.metadata["_lineage"] = {"parent_id": root_id, "root_id": root_id, "depth": 1}


def lineage_root_id(task: Task) -> str:
    return str(lineage_metadata(task)["root_id"] or task.id)


def lineage_parent_id(task: Task) -> str:
    return str(lineage_metadata(task)["parent_id"] or "")


def is_lineage_member(task: Task, root_id: str) -> bool:
    return bool(root_id) and (task.id == root_id or lineage_root_id(task) == root_id)


def priority_rank(task: Task) -> int:
    """Lower value means earlier execution.

    User-entered work always precedes verification-derived work.  Verification
    work is ordered by severity.  `priority` is only a tie-breaker inside these
    bands, so a low-priority user task cannot jump ahead of an urgent user task
    unless it is explicitly marked urgent.
    """
    if task.origin == "user":
        if task.metadata.get("urgent"):
            return 0
        return 10
    if task.origin == "verification":
        return {
            "blocker": 20,
            "critical": 30,
            "major": 40,
            "minor": 50,
            "none": 55,
        }[task.severity]
    return 60


def sort_key(task: Task) -> tuple[int, int, str, str]:
    return (priority_rank(task), task.priority, task.created_at, task.id)
