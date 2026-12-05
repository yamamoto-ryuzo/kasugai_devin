"""Rate-limit wait extraction and retry delay policy."""
from __future__ import annotations

import re

RATE_LIMIT_BUFFER_SECONDS = 600

_RATE_LIMIT_RE = re.compile(
    r"rate[-_ ]limit|usage[-_ ]limit|quota|too many requests|\b429\b|"
    r"billing[-_ ]limit|spending[-_ ]limit|料金上限|利用上限|使用上限|使用量上限|"
    r"レート制限|リクエスト制限",
    re.IGNORECASE,
)

_ENGLISH_UNIT = {
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
}


def _english_seconds(value: str, unit: str) -> int:
    return int(value) * _ENGLISH_UNIT[unit.lower()]


def extract_wait_seconds(text: str) -> int | None:
    """Extract a provider-specified wait from a rate-limit message, if present."""
    if not text or not _RATE_LIMIT_RE.search(text):
        return None

    retry_after = re.search(r"retry-after\s*[:=]?\s*(\d+)\b", text, re.IGNORECASE)
    if retry_after:
        return int(retry_after.group(1))

    combined = re.search(
        r"(\d+)\s*(hours?|hrs?|hr|h)\s*(?:and\s*)?(\d+)\s*(minutes?|mins?|min|m)\b",
        text,
        re.IGNORECASE,
    )
    if combined:
        return int(combined.group(1)) * 3600 + int(combined.group(3)) * 60

    english = re.search(
        r"(?:retry(?:\s+again)?|try\s+again|wait|resume)\s+(?:(?:after|in|for)\s+)?(\d+)\s*"
        r"(seconds?|secs?|sec|s|minutes?|mins?|min|m|hours?|hrs?|hr|h)\b",
        text,
        re.IGNORECASE,
    )
    if english:
        return _english_seconds(english.group(1), english.group(2))

    japanese = re.search(r"(?:あと\s*)?(\d+)\s*(秒|分|時間)後", text)
    if japanese:
        multiplier = {"秒": 1, "分": 60, "時間": 3600}[japanese.group(2)]
        return int(japanese.group(1)) * multiplier

    return None


def rate_limit_retry_delay_seconds(
    text: str, *, buffer_seconds: int = RATE_LIMIT_BUFFER_SECONDS
) -> int | None:
    """Return provider wait plus the safety buffer, or None when no wait is stated."""
    wait = extract_wait_seconds(text)
    if wait is None:
        return None
    return wait + buffer_seconds
