"""Run dependency audits only when the corresponding lockfiles exist."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys


def run_cargo_audit(root: Path) -> int:
    cargo = shutil.which("cargo")
    if not cargo:
        print("[security_audit] SKIP: cargo is not installed")
        return 0
    if not (root / "Cargo.toml").exists():
        print(f"[security_audit] SKIP: no Cargo.toml in {root}")
        return 0
    probe = subprocess.run([cargo, "audit", "--version"], capture_output=True, check=False)
    if probe.returncode:
        print("[security_audit] SKIP: cargo-audit is not installed")
        return 0
    return subprocess.run([cargo, "audit"], cwd=root, check=False).returncode


def run_npm_audit(root: Path) -> int:
    if not (root / "package.json").exists() or not (root / "package-lock.json").exists():
        print(f"[security_audit] SKIP: no npm manifest/lock pair in {root}")
        return 0
    npm = shutil.which("npm")
    if not npm:
        print("[security_audit] SKIP: npm is not installed")
        return 0
    return subprocess.run(
        [npm, "audit", "--audit-level=high"],
        cwd=root,
        check=False,
    ).returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cargo", action="append", default=[])
    parser.add_argument("--npm", action="append", default=[])
    args = parser.parse_args()
    code = 0
    for directory in args.cargo:
        code |= run_cargo_audit(Path(directory).resolve())
    for directory in args.npm:
        code |= run_npm_audit(Path(directory).resolve())
    return code


if __name__ == "__main__":
    sys.exit(main())
