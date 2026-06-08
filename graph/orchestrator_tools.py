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
from graph.blackboard_utils import merge_patch_review
from graph.pipeline_errors import (
    SubagentOutputError,
    SubagentPreconditionError,
    build_subagent_error_response,
    subagent_error_from_exception,
)
from graph.utils import apply_approved_batch_and_run_tests
from models import Blackboard
from models.patching import PatchReview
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
        "last_test_failure_kind": last_test.failure_kind if last_test else None,
        "last_test_collection_errors": last_test.collection_errors if last_test else None,
        "fixer_directives_set": bool(board.fixer_directives),
    }


@dataclass
class OrchestratorToolContext:
    board: Blackboard
    tracker: BudgetTracker
    callbacks: list[BaseCallbackHandler] | None = None
    _reviewer_failed_for_wave: int | None = None

    def _check_llm_budget(self) -> None:
        if self.tracker.check_llm_budget():
            raise BudgetExceeded("llm_calls", limits=self.tracker.limits, board=self.board)

    def read_blackboard_status(self) -> dict[str, Any]:
        """Return wave, manifest coverage, proposed patches, and last review/test snapshot."""
        self._check_llm_budget()
        return {"status": "ok", "blackboard": _board_summary(self.board)}

    def run_code_reviewer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Run code-reviewer-agent from the current blackboard (built-in task JSON)."""
        self._check_llm_budget()
        try:
            return invoke_code_reviewer(
                self.board,
                self.tracker,
                orchestrator_instructions=orchestrator_instructions or None,
                callbacks=self.callbacks,
            )
        except Exception as exc:
            return subagent_error_from_exception("code-reviewer-agent", exc)

    def run_web_search(
        self,
        target_packages: str = "",
        focus_apis: str = "",
        orchestrator_instructions: str = "",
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
                orchestrator_instructions=orchestrator_instructions or None,
                callbacks=self.callbacks,
            )
        except Exception as exc:
            return subagent_error_from_exception("web-search-agent", exc)

    def run_fixer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Run fixer-agent from the current blackboard (built-in task JSON)."""
        self._check_llm_budget()
        if self.tracker.check_fixer_budget():
            raise BudgetExceeded(
                "fixer_iterations", limits=self.tracker.limits, board=self.board
            )
        try:
            result = invoke_fixer(
                self.board,
                self.tracker,
                orchestrator_instructions=orchestrator_instructions or None,
                callbacks=self.callbacks,
            )
        except Exception as exc:
            return subagent_error_from_exception(
                "fixer-agent",
                exc,
                next_action="run_fixer",
            )

        self._reviewer_failed_for_wave = None
        return result

    def run_patch_reviewer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Review patches; on approval, deterministically apply and run tests before returning."""
        self._check_llm_budget()
        if self.board.proposed is None or not self.board.proposed.patches:
            return build_subagent_error_response(
                subagent="patch-reviewer-agent",
                error_code="precondition_failed",
                message="No proposed patches to review; call run_fixer() first.",
                retry_allowed=False,
                next_action="run_fixer",
            )

        wave_id = self.board.proposed.wave_id
        if self._reviewer_failed_for_wave == wave_id:
            return build_subagent_error_response(
                subagent="patch-reviewer-agent",
                error_code="subagent_failure",
                message=(
                    "Patch reviewer already failed for this wave; call run_fixer() "
                    "before run_patch_reviewer()."
                ),
                retry_allowed=False,
                next_action="run_fixer",
            )

        try:
            result = invoke_patch_reviewer(
                self.board,
                self.tracker,
                orchestrator_instructions=orchestrator_instructions or None,
                callbacks=self.callbacks,
            )
        except SubagentPreconditionError as exc:
            return subagent_error_from_exception("patch-reviewer-agent", exc)
        except Exception as exc:
            self._reviewer_failed_for_wave = wave_id
            message = str(exc)
            merge_patch_review(
                self.board,
                PatchReview(
                    items=[],
                    batch_decision="revise",
                    reviewer_summary=(
                        "Patch reviewer failed: "
                        f"{message}. Call run_fixer(); do not retry run_patch_reviewer "
                        "on this batch without a new fixer wave."
                    ),
                ),
            )
            error_code = (
                "invalid_subagent_output"
                if isinstance(exc, SubagentOutputError)
                else "subagent_failure"
            )
            return build_subagent_error_response(
                subagent="patch-reviewer-agent",
                error_code=error_code,
                message=message,
                retry_allowed=False,
                next_action="run_fixer",
            )

        batch_decision = result.get("batch_decision")
        if batch_decision == "approve":
            validation = apply_approved_batch_and_run_tests(self.board)
            result["validation"] = validation
            result["next_action"] = validation.get("next_action")
            if validation.get("tests_ran"):
                for key in (
                    "passed",
                    "total_tests",
                    "failed_tests",
                    "collection_errors",
                    "failure_kind",
                    "summary",
                    "output_tail",
                ):
                    if key in validation:
                        result[key] = validation[key]
        elif batch_decision == "revise":
            result["next_action"] = "run_fixer"
        else:
            result["next_action"] = None

        return result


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
    ]
