"""Recognise OpenRouter's daily free-tier quota so a campaign waits instead of failing tasks."""

from __future__ import annotations

import re

_DAILY_MARKERS = ("free-models-per-day", "openrouter_free_tier_daily")
_RESET_RE = re.compile(r"X-RateLimit-Reset['\"]?\s*:\s*['\"]?(\d{10,13})")


def daily_quota_reset_epoch(error_text: str) -> float | None:
    """Unix time (seconds) when the daily quota resets, or None if this is not that error."""
    if not any(marker in error_text for marker in _DAILY_MARKERS):
        return None
    match = _RESET_RE.search(error_text)
    if match is None:
        return None
    value = int(match.group(1))
    return value / 1000.0 if value > 10**11 else float(value)
