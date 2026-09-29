"""Recognise OpenRouter quota and credit errors so a campaign waits or stops instead of failing tasks."""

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


_CREDIT_MARKERS = ("Error code: 402", "'code': 402", "Insufficient credits", "requires more credits")


def is_credit_exhausted(error_text: str) -> bool:
    """True when OpenRouter refused the request because the paid balance ran out."""
    return any(marker in error_text for marker in _CREDIT_MARKERS)
