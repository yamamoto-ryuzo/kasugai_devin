"""Deterministic task selection."""
from __future__ import annotations

from datetime import datetime, timezone

from .models import Task, sort_key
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


def eligible_tasks(store: TaskStore) -> list[Task]:
    tasks = [
        t for t in store.list_tasks(states=["ready"])
        if store.repository_enabled(t.repo) and is_due(t) and store.dependencies_done(t)
    ]
    return sorted(tasks, key=sort_key)


def next_task(store: TaskStore) -> Task | None:
    tasks = eligible_tasks(store)
    return tasks[0] if tasks else None


def rate_limit_resume_candidate(store: TaskStore) -> Task | None:
    """Return the first queue candidate when it is a rate-limit retry.

    The candidate may still be waiting for ``defer_until``.  Ordinary ready
    work keeps priority over a retry, so this function intentionally does not
    skip ahead to a lower-priority rate-limited task.
    """
    tasks = [
        t for t in store.list_tasks(states=["ready"])
        if store.repository_enabled(t.repo) and store.dependencies_done(t)
    ]
    tasks = sorted(tasks, key=sort_key)
    task = tasks[0] if tasks else None
    if task and task.metadata.get("_rate_limit_retry"):
        return task
    return None


def queue_summary(store: TaskStore) -> dict[str, int]:
    states = ["inbox", "ready", "running", "needs_user", "blocked", "deferred", "done", "cancelled"]
    return {s: len(store.list_tasks(states=[s])) for s in states}
