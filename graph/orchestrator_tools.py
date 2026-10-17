"""Orchestrator-only tools: blackboard status, deterministic apply/test."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tools import StructuredTool

from graph.orchestrator_delegate import (
    invoke_fixer,
    invoke_patch_reviewer,
    invoke_web_search,
)
from graph.blackboard_utils import merge_patch_review
from graph.codeql_code_reviewer import (
    CODEQL_REVIEWER_NAME,
    invoke_codeql_code_reviewer,
    rescan_after_apply,
    review_response,
)
from graph.pipeline_errors import (
    SubagentOutputError,
    SubagentPreconditionError,
    build_subagent_error_response,
    subagent_error_from_exception,
)
from graph.target_member_check import with_target_member_check
from graph.utils import apply_approved_batch_and_run_tests, apply_approved_part_and_run_tests
from models import Blackboard
from models.patching import PatchReview
from utils.budget_tracker import BudgetExceeded, BudgetTracker


def _board_summary(board: Blackboard, budget: dict[str, Any]) -> dict[str, Any]:
    manifest = board.manifest
    review = board.last_review
    last_test = board.last_test
    return {
        "wave": board.wave,
        "budget": budget,
        "reviewer_rounds": board.reviewer_rounds,
        "manifest_coverage": manifest.coverage if manifest else None,
        "uncovered_packages": manifest.uncovered_packages if manifest else [],
        "manifest_removed_rows": (
            sum(1 for o in manifest.occurrences if o.api_status == "removed") if manifest else None
        ),
        "knowledge_notes": len(board.knowledge),
        "proposed_patches": len(board.proposed.patches) if board.proposed else 0,
        "last_review_decision": review.batch_decision if review else None,
        "last_test_passed": last_test.passed if last_test else None,
        "last_test_failure_kind": last_test.failure_kind if last_test else None,
        "last_test_collection_errors": last_test.collection_errors if last_test else None,
        "last_test_oracle": (
            {"passed": last_test.oracle.passed, "failed": last_test.oracle.failed}
            if last_test and last_test.oracle
            else None
        ),
        "fixer_directives_set": bool(board.fixer_directives),
    }


#: What the orchestrator is told `run_code_reviewer` does.
RUN_CODE_REVIEWER_DESCRIPTION = (
    "Deterministic CodeQL scan of the target repo (no model): every use of every "
    "package in the SBOM diff, each row marked api_status removed/kept/unknown against "
    "the package's API at the old and new version. On an interpreter upgrade the stdlib "
    "modules the repo imports are scanned as package `python` and only uses that no longer "
    "resolve on the new interpreter are kept. Merges the OccurrenceManifest onto the "
    "blackboard and returns coverage, per-status counts, the removed members with "
    "their files, and signature_changes: the number of kept rows whose parameters changed "
    "between the versions. Same result on every call; orchestrator_instructions do not change what "
    "is found. apply_approved_patches re-runs this scan after a successful apply."
)


@dataclass
class OrchestratorToolContext:
    board: Blackboard
    tracker: BudgetTracker
    callbacks: list[BaseCallbackHandler] | None = None
    #: Re-scan of the patched tree after a successful apply; None leaves the
    #: manifest as the reviewer left it.
    rescan: Callable[[Blackboard], dict[str, Any]] | None = None
    _reviewer_failed_for_wave: int | None = None
    _reviewed_waves: set[int] = field(default_factory=set)
    #: (wave, packages, focus APIs) of each successful research handoff.
    _researched: set[tuple[int, tuple[str, ...], tuple[str, ...]]] = field(default_factory=set)

    def _check_llm_budget(self) -> None:
        if self.tracker.check_llm_budget():
            raise BudgetExceeded("llm_calls", limits=self.tracker.limits, board=self.board)

    @contextmanager
    def _running(self, subagent: str, calls: list[int] | None = None) -> Iterator[None]:
        """Mark `subagent` as running (an abort records it) and append the model calls it made to `calls`."""
        board = self.board
        board.running_subagent, before = subagent, board.llm_calls
        try:
            yield
        finally:
            board.running_subagent = None
            if calls is not None and board.llm_calls > before:
                calls.append(board.llm_calls - before)

    def read_blackboard_status(self) -> dict[str, Any]:
        """Return wave, LLM-call budget, manifest coverage, proposed patches, and last review/test snapshot."""
        self._check_llm_budget()
        return {"status": "ok", "blackboard": _board_summary(self.board, self.tracker.status())}

    def run_code_reviewer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Scan the target repo and merge the OccurrenceManifest onto the blackboard.

        `orchestrator_instructions` is accepted so every handoff looks alike, but the
        scan is deterministic and ignores it.
        """
        self._check_llm_budget()
        try:
            return invoke_codeql_code_reviewer(self.board)
        except Exception as exc:
            return subagent_error_from_exception(CODEQL_REVIEWER_NAME, exc)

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
        request = (
            self.board.wave,
            tuple(sorted(p.lower() for p in packages or [])),
            tuple(sorted(a.lower() for a in apis or [])),
        )
        if request in self._researched:
            return build_subagent_error_response(
                subagent="web-search-agent",
                error_code="duplicate_research",
                message=(
                    "These APIs were already researched in this wave; the notes are on the "
                    "blackboard and reach the fixer. Call run_fixer, or run_web_search with "
                    "new focus_apis."
                ),
                retry_allowed=False,
                next_action="run_fixer",
            )
        try:
            with self._running("web-search-agent"):
                result = invoke_web_search(
                    self.board,
                    self.tracker,
                    target_packages=packages,
                    focus_apis=apis,
                    orchestrator_instructions=orchestrator_instructions or None,
                    callbacks=self.callbacks,
                )
        except BudgetExceeded:
            raise
        except Exception as exc:
            return subagent_error_from_exception("web-search-agent", exc)
        if result["status"] == "ok":
            self._researched.add(request)
        return result

    def run_fixer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Run fixer-agent from the current blackboard (built-in task JSON), within this round's call cap."""
        self._check_llm_budget()
        if self.tracker.check_fixer_budget():
            raise BudgetExceeded(
                "fixer_iterations", limits=self.tracker.limits, board=self.board
            )
        self.tracker.check_progress()
        round_cap = self.tracker.next_fixer_round_cap()
        if round_cap == 0:
            return self._refuse_round()
        try:
            with self._running("fixer-agent", self.board.fixer_round_calls):
                result = invoke_fixer(
                    self.board,
                    self.tracker,
                    orchestrator_instructions=orchestrator_instructions or None,
                    callbacks=self.callbacks,
                    round_call_cap=round_cap,
                )
        except BudgetExceeded:
            raise
        except Exception as exc:
            return subagent_error_from_exception(
                "fixer-agent",
                exc,
                next_action="run_fixer",
            )

        self._reviewer_failed_for_wave = None
        batch = self.board.proposed
        if result.get("status") == "ok" and batch is not None:
            result["fixer_summary"] = batch.fixer_summary
            result["api_mappings"] = batch.api_mappings
            result["patch_files"] = [patch.file_path for patch in batch.patches]
        result["budget"] = self.tracker.status()
        return result

    def _refuse_round(self) -> dict[str, Any]:
        """Below the reserve a new round could not be reviewed: say what is left to do instead."""
        self.board.stop_reason = "llm_reserve"
        proposed = self.board.proposed
        pending = bool(proposed and proposed.patches and proposed.wave_id not in self._reviewed_waves)
        budget = self.tracker.status()
        response = build_subagent_error_response(
            subagent="fixer-agent",
            error_code="budget_reserve",
            message=(
                f"Only {budget['llm_calls_remaining']} LLM calls remain and {budget['reserve']} are kept for a patch "
                "review, so no new fixer round starts. "
                + ("Call run_patch_reviewer on the proposed batch, then finish." if pending else "Finish the run.")
            ),
            retry_allowed=False,
            next_action="run_patch_reviewer" if pending else None,
        )
        response["budget"] = budget
        return response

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
            with self._running("patch-reviewer-agent", self.board.reviewer_pass_calls):
                result = invoke_patch_reviewer(
                    self.board,
                    self.tracker,
                    orchestrator_instructions=orchestrator_instructions or None,
                    callbacks=self.callbacks,
                )
        except BudgetExceeded:
            raise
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

        self._reviewed_waves.add(wave_id)
        batch_decision = result.get("batch_decision")
        if batch_decision == "approve":
            self._report_validation(result, apply_approved_batch_and_run_tests(self.board, self.rescan))
        elif batch_decision == "revise":
            partial = apply_approved_part_and_run_tests(self.board, self.rescan)
            if partial is not None:
                self._report_validation(result, partial)
            result["next_action"] = "run_fixer"
        else:
            result["next_action"] = None
        self._report_review(result, wave_id)
        result["budget"] = self.tracker.status()
        return result

    def _report_review(self, result: dict[str, Any], wave_id: int) -> None:
        """What the next fixer handoff needs: the reviewer's summary, why each file went back, which test edits landed."""
        review = self.board.last_review
        if review is not None:
            result["reviewer_summary"] = review.reviewer_summary
            result["revise_reasons"] = {
                item.file_path: item.revise_instructions or "revise"
                for item in review.items
                if item.decision == "revise"
            }
        result["accepted_test_edits"] = [
            record.file_path
            for record in self.board.test_edit_log
            if record.wave == wave_id and record.verdict == "accepted"
        ]

    @staticmethod
    def _report_validation(result: dict[str, Any], validation: dict[str, Any]) -> None:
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


def build_orchestrator_tools(
    board: Blackboard,
    tracker: BudgetTracker,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> list[StructuredTool]:
    """Tools bound to a single run's blackboard and budget tracker."""
    ctx = OrchestratorToolContext(
        board=board,
        tracker=tracker,
        callbacks=callbacks,
        rescan=with_target_member_check(rescan_after_apply),
    )
    return [
        StructuredTool.from_function(ctx.read_blackboard_status),
        StructuredTool.from_function(
            ctx.run_code_reviewer, description=RUN_CODE_REVIEWER_DESCRIPTION
        ),
        StructuredTool.from_function(ctx.run_web_search),
        StructuredTool.from_function(ctx.run_fixer),
        StructuredTool.from_function(ctx.run_patch_reviewer),
    ]
