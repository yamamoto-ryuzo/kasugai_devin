"""Launch a dedicated interactive Devin session for one queue task."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
from typing import Any


def build_worker_launch_command(
    cfg: dict[str, Any],
    prompt_path: str | Path,
    repo: str | Path,
) -> list[str]:
    """Build a visible Devin CLI command for a dedicated worker session."""
    exe = str(cfg.get("devinExe", ""))
    repo_path = str(Path(repo).resolve())
    prompt = str(Path(prompt_path).resolve())
    devin_args = [exe, "--prompt-file", prompt]
    if os.name == "nt":
        return ["cmd.exe", "/c", "start", "KASUGAI Devin worker", "/D", repo_path, *devin_args]
    return devin_args


def launch_task_worker(cfg: dict[str, Any], prompt_path: str | Path, task) -> list[str]:
    """Start a visible Devin session dedicated to one already-claimed task."""
    exe = Path(str(cfg.get("devinExe", "")))
    if not exe.is_file():
        raise FileNotFoundError(f"Devin executable が見つかりません: {exe}")
    repo_path = Path(task.repo).resolve()
    if not repo_path.is_dir():
        raise FileNotFoundError(f"repo が見つかりません: {repo_path}")
    command = build_worker_launch_command(cfg, prompt_path, repo_path)
    subprocess.Popen(command, cwd=str(repo_path), close_fds=True)
    return command
