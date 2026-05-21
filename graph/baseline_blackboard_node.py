"""Baseline tests node writing ``TestRunSnapshot`` onto the blackboard."""

from __future__ import annotations

from typing import Any

from graph.utils import build_test_run_snapshot
from models import Blackboard
from tools import execution
from utils import log_write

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
        log_write(
            f"  [baseline_tests] WARNING  Baseline tests could not run: "
            f"{result.get('message', result)}"
        )
    snapshot = build_test_run_snapshot(result) if isinstance(result, dict) else build_test_run_snapshot(
        {"status": "error", "message": str(result)}
    )
    log_write(
        f"  [baseline_tests] SUMMARY  passed={snapshot.passed} "
        f"total={snapshot.total_tests} failed={snapshot.failed_tests}"
    )
    board.baseline = snapshot
    return {"blackboard": board.model_dump(mode="json")}
