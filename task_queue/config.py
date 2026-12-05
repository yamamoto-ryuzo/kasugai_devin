"""Configuration loading for kasugai_devin."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATHS = [
    Path(os.environ.get("KASUGAI_DEVIN_CONFIG", "")) if os.environ.get("KASUGAI_DEVIN_CONFIG") else None,
    Path("C:/devin/.devin/kasugai-devin.config.json"),
    Path.home() / ".config" / "kasugai_devin" / "config.json",
    Path(__file__).resolve().parents[1] / "config" / "config.local.json",
]

DEFAULTS: dict[str, Any] = {
    "stateDir": os.environ.get("KASUGAI_DEVIN_STATE_DIR", "C:/devin/.devin/task-queue"),
    "devinExe": r"C:\Users\ryu.RYU-NOTE\AppData\Local\Programs\Devin\resources\app\extensions\windsurf\devin\bin\devin.exe",
    "maxConcurrentTasks": 1,
    "heartbeatTimeoutSec": 1200,
    "cooldownSec": 30,
    "maxTasksPerRun": 5,
    "quietHours": [],
    "autoAllowCommands": [
        "git status", "git diff", "git log", "python -m unittest", "python -m pytest",
        "npm test", "npm run test", "cargo test", "cargo check"
    ],
    "repos": {},
}


def find_config(explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit)
    for p in DEFAULT_CONFIG_PATHS:
        if p and p.exists():
            return p
    return None


def load_config(explicit: str | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = find_config(explicit)
    if path:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        for key, value in loaded.items():
            if key == "repos":
                merged = dict(cfg.get("repos", {}))
                merged.update(value)
                cfg[key] = merged
            else:
                cfg[key] = value
        cfg["configPath"] = str(path)
    return cfg


def state_dir(cfg: dict[str, Any]) -> Path:
    return Path(cfg["stateDir"]).expanduser()


def db_path(cfg: dict[str, Any]) -> Path:
    """Legacy name retained for callers; persistent task storage is a repo registry."""
    return state_dir(cfg) / "repositories.json"


def handoff_path(cfg: dict[str, Any]) -> Path:
    return state_dir(cfg) / "ORCHESTRATION_STATE.md"


def notifications_path(cfg: dict[str, Any]) -> Path:
    return state_dir(cfg) / "USER_NOTIFICATIONS.md"
