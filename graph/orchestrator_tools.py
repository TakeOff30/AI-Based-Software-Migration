"""Orchestrator-only tools: blackboard status, deterministic apply/test."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tools import StructuredTool

from graph.orchestrator_delegate import (
    invoke_code_reviewer,
    invoke_fixer,
    invoke_patch_reviewer,
    invoke_web_search,
)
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
    callbacks: list[BaseCallbackHandler] | None = None

    def _check_llm_budget(self) -> None:
        if self.tracker.check_llm_budget():
            raise BudgetExceeded("llm_calls", limits=self.tracker.limits, board=self.board)

    def read_blackboard_status(self) -> dict[str, Any]:
        """Return wave, manifest coverage, proposed patches, and last review/test snapshot."""
        self._check_llm_budget()
        return {"status": "ok", "blackboard": _board_summary(self.board)}

    def apply_approved_patches(self) -> dict[str, Any]:
        """Apply the current ProposedPatchBatch to the target repo (orchestrator after patch review)."""
        self._check_llm_budget()
        try:
            report = apply_proposed_batch(self.board)
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}
        errors = [
            {"file_path": r.file_path, "error": r.error}
            for r in report.results
            if r.status == "failed" and r.error
        ]
        failed = sum(1 for r in report.results if r.status == "failed")
        if failed > 0:
            lines = [
                f"Patch apply failed for {item['file_path']}: {item['error']}"
                for item in errors
            ]
            self.board.fixer_directives = "\n".join(lines) if lines else "Patch apply failed."
        return {
            "status": "ok",
            "applied": sum(1 for r in report.results if r.status == "applied"),
            "failed": failed,
            "skipped": sum(1 for r in report.results if r.status == "skipped"),
            "errors": errors,
        }

    def run_tests_after_apply(self) -> dict[str, Any]:
        """Run migration tests on the target repo and set fixer_directives when tests fail."""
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

    def run_code_reviewer(self, orchestrator_hints: str = "") -> dict[str, Any]:
        """Run code-reviewer-agent from the current blackboard (built-in task JSON)."""
        self._check_llm_budget()
        try:
            return invoke_code_reviewer(
                self.board,
                self.tracker,
                orchestrator_hints=orchestrator_hints or None,
                callbacks=self.callbacks,
            )
        except Exception as exc:
            return {"status": "error", "subagent": "code-reviewer-agent", "message": str(exc)}

    def run_web_search(
        self,
        target_packages: str = "",
        focus_apis: str = "",
    ) -> dict[str, Any]:
        """Run web-search-agent from the current blackboard (built-in task JSON)."""
        self._check_llm_budget()
        packages = [p.strip() for p in target_packages.split(",") if p.strip()] or None
        apis = [a.strip() for a in focus_apis.split(",") if a.strip()] or None
        try:
            return invoke_web_search(
                self.board,
                self.tracker,
                target_packages=packages,
                focus_apis=apis,
                callbacks=self.callbacks,
            )
        except Exception as exc:
            return {"status": "error", "subagent": "web-search-agent", "message": str(exc)}

    def run_fixer(self) -> dict[str, Any]:
        """Run fixer-agent from the current blackboard (built-in task JSON)."""
        self._check_llm_budget()
        if self.tracker.check_fixer_budget():
            raise BudgetExceeded(
                "fixer_iterations", limits=self.tracker.limits, board=self.board
            )
        try:
            return invoke_fixer(self.board, self.tracker, callbacks=self.callbacks)
        except Exception as exc:
            return {"status": "error", "subagent": "fixer-agent", "message": str(exc)}

    def run_patch_reviewer(self) -> dict[str, Any]:
        """Run patch-reviewer-agent from the current blackboard (built-in task JSON)."""
        self._check_llm_budget()
        try:
            return invoke_patch_reviewer(self.board, self.tracker, callbacks=self.callbacks)
        except Exception as exc:
            return {"status": "error", "subagent": "patch-reviewer-agent", "message": str(exc)}


def build_orchestrator_tools(
    board: Blackboard,
    tracker: BudgetTracker,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> list[StructuredTool]:
    """Tools bound to a single run's blackboard and budget tracker."""
    ctx = OrchestratorToolContext(board=board, tracker=tracker, callbacks=callbacks)
    return [
        StructuredTool.from_function(ctx.read_blackboard_status),
        StructuredTool.from_function(ctx.run_code_reviewer),
        StructuredTool.from_function(ctx.run_web_search),
        StructuredTool.from_function(ctx.run_fixer),
        StructuredTool.from_function(ctx.run_patch_reviewer),
        StructuredTool.from_function(ctx.apply_approved_patches),
        StructuredTool.from_function(ctx.run_tests_after_apply),
    ]
