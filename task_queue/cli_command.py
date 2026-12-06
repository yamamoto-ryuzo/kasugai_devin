"""Command-line invocation helpers shared by hooks and worker prompts."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any


def hook_entry_path() -> Path:
    return Path(__file__).resolve().with_name("hook_entry.py")


def launcher_command(cfg: dict[str, Any] | None = None) -> str:
    command = f'"{sys.executable}" "{hook_entry_path()}"'
    config_path = str((cfg or {}).get("configPath", ""))
    if config_path:
        command += f' --config "{config_path}"'
    return command
