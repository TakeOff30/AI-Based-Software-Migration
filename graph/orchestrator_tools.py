"""Orchestrator-only tools: blackboard status, deterministic apply/test."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.tools import StructuredTool

from graph.utils import (
    apply_proposed_batch,
    format_test_failures_as_directives,
    run_migration_tests,
)
from models import Blackboard
from utils.budget_tracker import BudgetExceeded, BudgetTracker


def _board_summary(board: Blackboard) -> dict[str, Any]:
    manifest = board.manifest
    review = board.last_review
    last_test = board.last_test
    return {
        "wave": board.wave,
        "llm_calls": board.llm_calls,
        "fixer_iterations": board.fixer_iterations,
        "reviewer_rounds": board.reviewer_rounds,
        "manifest_coverage": manifest.coverage if manifest else None,
        "uncovered_packages": manifest.uncovered_packages if manifest else [],
        "knowledge_notes": len(board.knowledge),
        "proposed_patches": len(board.proposed.patches) if board.proposed else 0,
        "last_review_decision": review.batch_decision if review else None,
        "last_test_passed": last_test.passed if last_test else None,
        "fixer_directives_set": bool(board.fixer_directives),
    }


@dataclass
class OrchestratorToolContext:
    board: Blackboard
    tracker: BudgetTracker

    def _check_llm_budget(self) -> None:
        if self.tracker.check_llm_budget():
            raise BudgetExceeded("llm_calls", limits=self.tracker.limits, board=self.board)

    def read_blackboard_status(self) -> dict[str, Any]:
        self._check_llm_budget()
        return {"status": "ok", "blackboard": _board_summary(self.board)}

    def apply_approved_patches(self) -> dict[str, Any]:
        self._check_llm_budget()
        try:
            report = apply_proposed_batch(self.board)
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}
        return {
            "status": "ok",
            "applied": sum(1 for r in report.results if r.status == "applied"),
            "failed": sum(1 for r in report.results if r.status == "failed"),
            "skipped": sum(1 for r in report.results if r.status == "skipped"),
        }

    def run_tests_after_apply(self) -> dict[str, Any]:
        self._check_llm_budget()
        snapshot = run_migration_tests(self.board)
        if not snapshot.passed:
            self.board.fixer_directives = format_test_failures_as_directives(snapshot)
        return {
            "status": "ok",
            "passed": snapshot.passed,
            "failed_tests": snapshot.failed_tests,
            "total_tests": snapshot.total_tests,
        }


def build_orchestrator_tools(
    board: Blackboard,
    tracker: BudgetTracker,
) -> list[StructuredTool]:
    """Tools bound to a single run's blackboard and budget tracker."""
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    return [
        StructuredTool.from_function(ctx.read_blackboard_status),
        StructuredTool.from_function(ctx.apply_approved_patches),
        StructuredTool.from_function(ctx.run_tests_after_apply),
    ]
