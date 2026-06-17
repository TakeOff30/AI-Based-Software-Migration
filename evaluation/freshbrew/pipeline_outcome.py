"""Parse ``MigrationOutcome`` JSON emitted by ``freshbrew_pipeline_entry``."""

from __future__ import annotations

import json
import re

_OUTCOME_MARKER = "=== PIPELINE OUTCOME ==="


def extract_migration_outcome(stdout: str) -> dict | None:
    """Return the last JSON object with a ``status`` field from pipeline stdout."""
    if not stdout or not stdout.strip():
        return None

    lines = stdout.splitlines()
    for line in reversed(lines):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        parsed = _try_parse_outcome(candidate)
        if parsed is not None:
            return parsed

    marker_idx = stdout.rfind(_OUTCOME_MARKER)
    if marker_idx >= 0:
        tail = stdout[marker_idx + len(_OUTCOME_MARKER) :]
        for match in re.finditer(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", tail, flags=re.DOTALL):
            parsed = _try_parse_outcome(match.group(0))
            if parsed is not None:
                return parsed

    return None


def _try_parse_outcome(text: str) -> dict | None:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, dict) and payload.get("status") in {"success", "abort"}:
        return payload
    return None


def summarize_pipeline_outcome(outcome: dict) -> dict:
    """Compact fields for FreshBrew ``result.yaml``."""
    keys = (
        "status",
        "tests_passed",
        "abort_reason",
        "budget_exceeded",
        "fixer_iterations",
        "llm_calls",
        "fixer_iterations_limit",
        "llm_calls_limit",
    )
    return {key: outcome[key] for key in keys if key in outcome}


def short_agent_error(message: str, *, stdout: str = "") -> str:
    """Prefer structured abort reason over embedding the full run log."""
    outcome = extract_migration_outcome(stdout)
    if outcome:
        reason = outcome.get("abort_reason")
        if reason:
            parts = [str(reason)]
            if outcome.get("budget_exceeded"):
                parts.append(f"budget={outcome['budget_exceeded']}")
            if outcome.get("status"):
                parts.append(f"status={outcome['status']}")
            return "; ".join(parts)

    if len(message) <= 500:
        return message
    return f"{message[:500]}... (see stdout.log)"
