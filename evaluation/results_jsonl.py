"""Robust parsing for timemachine JSONL result files (one JSON object per line)."""

from __future__ import annotations

import json
import re
from pathlib import Path

_REPO_NAME_KV_RE = re.compile(r'"repo_name"\s*:\s*"([^"]*)"')


def salvage_repo_name(line: str) -> str | None:
    """Best-effort ``repo_name`` when ``json.loads`` fails on a truncated line."""
    match = _REPO_NAME_KV_RE.search(line)
    return match.group(1) if match else None


def load_completed_repo_names(results_path: Path) -> set[str]:
    """``repo_name`` values for resume; tolerates corrupt lines (e.g. interrupted write)."""
    if not results_path.exists():
        return set()
    completed: set[str] = set()
    with results_path.open(encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                completed.add(json.loads(line)["repo_name"])
            except json.JSONDecodeError as exc:
                salvaged = salvage_repo_name(line)
                if salvaged:
                    print(
                        f"  WARN: malformed JSONL line {lineno} in {results_path} ({exc}); "
                        f"counting {salvaged!r} as completed (truncated record)."
                    )
                    completed.add(salvaged)
                else:
                    print(
                        f"  WARN: skipping unreadable JSONL line {lineno} in "
                        f"{results_path}: {exc}"
                    )
            except KeyError:
                print(f"  WARN: line {lineno} in {results_path} missing repo_name; skipping")
    return completed


def load_valid_result_dicts(results_path: Path) -> list[dict]:
    """Records for metrics / analysis; drops lines that are not valid JSON objects."""
    rows: list[dict] = []
    with results_path.open(encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                print(
                    f"  WARN: skipping malformed JSONL line {lineno} in "
                    f"{results_path}: {exc}"
                )
                continue
            if not isinstance(obj, dict):
                print(f"  WARN: line {lineno} in {results_path} is not a JSON object; skipping")
                continue
            rows.append(obj)
    return rows
