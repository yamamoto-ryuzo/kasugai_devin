"""Control-prompt metadata for dedicated one-task worker sessions."""
from __future__ import annotations

import re

TASK_WORKER_PROMPT_MARKER = "KASUGAI_TASK_WORKER_CONTROL_V1"
_CONTROL_RE = re.compile(
    rf"^{re.escape(TASK_WORKER_PROMPT_MARKER)}\s+task_id=(?P<task_id>\S+)\s+run_id=(?P<run_id>\S+)\s*$"
)


def task_worker_control_line(task_id: str, run_id: str) -> str:
    return f"{TASK_WORKER_PROMPT_MARKER} task_id={task_id} run_id={run_id}"


def parse_task_worker_control_prompt(prompt: str) -> dict[str, str] | None:
    """Return task/run ids when a prompt is a worker control prompt.

    Only the first line is authoritative.  The rest of the prompt is the actual
    worker instruction text and may contain arbitrary Markdown.
    """
    first = next((line.strip() for line in prompt.splitlines() if line.strip()), "")
    match = _CONTROL_RE.match(first)
    if not match:
        return None
    return {"task_id": match.group("task_id"), "run_id": match.group("run_id")}
