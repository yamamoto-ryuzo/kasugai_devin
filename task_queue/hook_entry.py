"""Executable entry point used by generated Devin lifecycle hooks.

Devin hooks may run with another repository as the working directory.  Adding
this package's parent directory makes `python task_queue/hook_entry.py ...`
behave like `python -m task_queue ...` regardless of that cwd.
"""
from __future__ import annotations

from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task_queue.__main__ import main


if __name__ == "__main__":
    raise SystemExit(main())
