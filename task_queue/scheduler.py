"""Deterministic task selection."""
from __future__ import annotations

from datetime import datetime, timezone

from .models import Task, is_lineage_member, lineage_root_id, sort_key
from .store import TaskStore


def _parse_time(text: str) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_due(task: Task, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    until = _parse_time(task.defer_until)
    return until is None or until <= now


def _scope_sort_key(store: TaskStore, root_id: str, tasks: list[Task]):
    # Children inherit the root parent's priority band and creation time.  This
    # keeps the global invariant (urgent/user before verification) intact while
    # still exhaustively ordering an older parent scope before later parents.
    root = store.get(root_id)
    return sort_key(root or tasks[0])


def eligible_tasks(store: TaskStore, root_id: str = "") -> list[Task]:
    """Return due ready tasks in deterministic parent-scope order.

    Child tasks inherit their root parent's ordering key, so work belonging to
    an older parent scope is exhausted before later parent scopes without
    breaking the global urgent/user/verification priority invariant.  Passing
    `root_id` narrows the result to one parent scope; this is the primitive
    used by scoped claim.
    """
    tasks = [
        t for t in store.list_tasks(states=["ready"])
        if store.repository_enabled(t.repo) and is_due(t) and store.dependencies_done(t)
    ]
    if root_id:
        tasks = [task for task in tasks if is_lineage_member(task, root_id)]
    tasks = sorted(tasks, key=sort_key)
    grouped: dict[str, list[Task]] = {}
    for task in tasks:
        grouped.setdefault(lineage_root_id(task), []).append(task)
    ordered_groups = sorted(
        grouped.items(),
        key=lambda item: _scope_sort_key(store, item[0], item[1]),
    )
    return [task for _, members in ordered_groups for task in members]


def next_task(store: TaskStore, root_id: str = "") -> Task | None:
    tasks = eligible_tasks(store, root_id=root_id)
    return tasks[0] if tasks else None


def queue_summary(store: TaskStore) -> dict[str, int]:
    states = ["inbox", "ready", "running", "needs_user", "blocked", "deferred", "done", "cancelled"]
    return {s: len(store.list_tasks(states=[s])) for s in states}
