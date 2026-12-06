"""Completion evidence checks for dedicated one-task worker runs."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


_MISSING_VALUES = {"", "なし", "未実施", "未検証", "not run", "not tested", "none", "n/a"}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value if _text(item)).strip()
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def _meaningful(value: Any) -> bool:
    text = _text(value)
    return bool(text) and text.lower() not in _MISSING_VALUES


def load_result_json(path: str | Path) -> tuple[dict[str, Any] | None, str]:
    result_path = Path(path)
    if not result_path.exists():
        return None, f"result JSON がありません: {result_path}"
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"result JSON を読めません: {exc}"
    if not isinstance(data, dict):
        return None, "result JSON の最上位は object である必要があります"
    return data, ""


def completion_report(run: Any) -> dict[str, Any]:
    """Inspect completion evidence for one run.

    Runs without result_path are direct/user-session runs and are skipped: they
    are governed by the lifecycle prompt rather than the dedicated worker file
    contract.  Dedicated worker runs always receive result_path at claim time,
    so a missing/invalid file means the worker must not close the run as done.
    """
    row = dict(run)
    result_path = str(row.get("result_path") or "")
    report: dict[str, Any] = {
        "run_id": row.get("run_id", ""),
        "task_id": row.get("task_id", ""),
        "result_path": result_path,
        "status": "skipped-no-worker-result-contract",
        "issues": [],
        "summary": "",
        "verification": "",
    }
    if not result_path:
        return report

    data, error = load_result_json(result_path)
    if error:
        report["status"] = "failed"
        report["issues"].append(error)
        return report

    assert data is not None
    status = _text(data.get("status")).lower()
    summary = _text(data.get("summary"))
    verification = _text(data.get("verification"))
    report.update({"summary": summary, "verification": verification})

    issues: list[str] = []
    if status != "success":
        issues.append(f'result JSON の status は success である必要があります: {status or "(empty)"}')
    if not _meaningful(summary):
        issues.append("result JSON に完了内容を示す summary がありません")
    if not _meaningful(verification):
        issues.append("result JSON に実行した検証コマンドと結果を示す verification がありません")
    report["issues"] = issues
    report["status"] = "ok" if not issues else "failed"
    return report


def merged_completion_summary(cli_summary: str, report: dict[str, Any]) -> str:
    """Return a RESULTS-safe summary that carries verification evidence."""
    summary = (cli_summary or "").strip() or str(report.get("summary") or "").strip()
    verification = str(report.get("verification") or "").strip()
    if verification and verification not in summary:
        summary = f"{summary}\n検証: {verification}" if summary else f"検証: {verification}"
    return summary
