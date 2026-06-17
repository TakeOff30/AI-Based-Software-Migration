"""Orchestrator-only tools: blackboard status and subagent delegates."""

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
from graph.pipeline_errors import (
    SubagentPreconditionError,
    build_subagent_error_response,
    subagent_error_from_exception,
)
from graph.utils import apply_and_test_proposed_batch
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
        "last_test_total_tests": last_test.total_tests if last_test else None,
        "last_test_failed_tests": last_test.failed_tests if last_test else None,
        "last_test_failure_kind": last_test.failure_kind if last_test else None,
        "last_test_collection_errors": last_test.collection_errors if last_test else None,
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
        """Run fixer-agent, then apply patches and run tests when patches were proposed."""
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

        if result.get("patches", 0) > 0:
            chain = apply_and_test_proposed_batch(self.board)
            result["apply"] = {
                "applied": chain.get("applied", 0),
                "failed": chain.get("failed", 0),
                "skipped": chain.get("skipped", 0),
                "errors": chain.get("errors", []),
            }
            if chain.get("error"):
                result["apply"]["error"] = chain["error"]
            result["tests"] = chain.get("tests")
            result["tests_passed"] = chain.get("tests_passed")
        return result

    def run_patch_reviewer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Run optional patch-reviewer-agent (advisory when tests fail, precision when tests pass)."""
        if self.board.proposed is None or not self.board.proposed.patches:
            return build_subagent_error_response(
                subagent="patch-reviewer-agent",
                error_code="precondition_failed",
                message="No proposed patches to review; call run_fixer() first.",
                retry_allowed=False,
                next_action="run_fixer",
            )

        tests_passed = bool(self.board.last_test and self.board.last_test.passed)
        try:
            self._check_llm_budget()
        except BudgetExceeded:
            return {
                "status": "error",
                "subagent": "patch-reviewer-agent",
                "error_code": "budget_exceeded",
                "advisory": True,
                "tests_passed": tests_passed,
                "message": "Patch reviewer skipped: LLM call budget exhausted.",
                "retry_allowed": False,
            }

        try:
            result = invoke_patch_reviewer(
                self.board,
                self.tracker,
                orchestrator_instructions=orchestrator_instructions or None,
                callbacks=self.callbacks,
            )
        except SubagentPreconditionError as exc:
            return subagent_error_from_exception("patch-reviewer-agent", exc)
        except BudgetExceeded:
            return {
                "status": "error",
                "subagent": "patch-reviewer-agent",
                "error_code": "budget_exceeded",
                "advisory": True,
                "tests_passed": tests_passed,
                "message": "Patch reviewer skipped: LLM call budget exhausted.",
                "retry_allowed": False,
            }
        except Exception as exc:
            if tests_passed:
                return {
                    "status": "error",
                    "subagent": "patch-reviewer-agent",
                    "error_code": "subagent_failure",
                    "advisory": True,
                    "tests_passed": True,
                    "message": str(exc),
                    "retry_allowed": True,
                }
            return subagent_error_from_exception(
                "patch-reviewer-agent",
                exc,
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
