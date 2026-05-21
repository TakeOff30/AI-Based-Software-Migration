"""Baseline tests node writing ``TestRunSnapshot`` onto the blackboard."""

from __future__ import annotations

import logging
from typing import Any

from graph.utils import build_test_run_snapshot
from models import Blackboard
from tools import execution

logger = logging.getLogger(__name__)

_BASELINE_TAIL_LINES = 2500


def baseline_blackboard_node(state: dict[str, Any]) -> dict[str, Any]:
    raw_board = state.get("blackboard")
    if not raw_board:
        raise ValueError("baseline_blackboard_node requires blackboard in state")
    board = Blackboard.model_validate(raw_board)
    spec = board.spec
    result = execution.run_tests(
        spec.test_command,
        str(spec.target_repo_path),
        timeout_seconds=120,
        truncate_tail_lines=_BASELINE_TAIL_LINES,
    )
    if isinstance(result, dict) and result.get("status") != "success":
        logger.warning(
            "Baseline tests could not run: %s",
            result.get("message", result),
        )
    snapshot = build_test_run_snapshot(result) if isinstance(result, dict) else build_test_run_snapshot(
        {"status": "error", "message": str(result)}
    )
    board.baseline = snapshot
    return {"blackboard": board.model_dump(mode="json")}
