"""Orchestrator-only tools: blackboard status, deterministic apply/test."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tools import StructuredTool

from graph.orchestrator_delegate import (
    invoke_code_reviewer,
    invoke_fixer,
    invoke_patch_reviewer,
    invoke_web_search,
)
from graph.api_status import annotate_blackboard_manifest
from graph.blackboard_utils import merge_patch_review
from graph.codeql_code_reviewer import (
    CODEQL_REVIEWER_NAME,
    invoke_codeql_code_reviewer,
    rescan_after_apply,
    review_response,
)
from graph.retriever_choice import RETRIEVER_CODEQL, resolve_code_retriever
from graph.subagents.code_reviewer import CODE_REVIEWER_AGENT_NAME
from graph.pipeline_errors import (
    SubagentOutputError,
    SubagentPreconditionError,
    build_subagent_error_response,
    subagent_error_from_exception,
)
from graph.utils import (
    apply_proposed_batch,
    build_test_run_tool_response,
    format_test_failures_as_directives,
    run_migration_tests,
)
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
        "manifest_removed_rows": (
            sum(1 for o in manifest.occurrences if o.api_status == "removed") if manifest else None
        ),
        "knowledge_notes": len(board.knowledge),
        "proposed_patches": len(board.proposed.patches) if board.proposed else 0,
        "last_review_decision": review.batch_decision if review else None,
        "last_test_passed": last_test.passed if last_test else None,
        "last_test_failure_kind": last_test.failure_kind if last_test else None,
        "last_test_collection_errors": last_test.collection_errors if last_test else None,
        "fixer_directives_set": bool(board.fixer_directives),
    }


#: What the orchestrator is told `run_code_reviewer` does, per reviewer. The tool
#: is the same; what comes back and how far instructions reach differ.
RUN_CODE_REVIEWER_DESCRIPTIONS = {
    RETRIEVER_CODEQL: (
        "Deterministic CodeQL scan of the target repo (no model): every use of every "
        "package in the SBOM diff, each row marked api_status removed/kept/unknown against "
        "the package's API at the old and new version. On an interpreter upgrade the stdlib "
        "modules the repo imports are scanned as package `python` and only uses that no longer "
        "resolve on the new interpreter are kept. Merges the OccurrenceManifest onto the "
        "blackboard and returns coverage, per-status counts and the removed members with "
        "their files. Same result on every call; orchestrator_instructions do not change what "
        "is found. apply_approved_patches re-runs this scan after a successful apply."
    ),
    "llm": (
        "Run code-reviewer-agent from the current blackboard (built-in task JSON): a ReAct "
        "agent searches the target repo for call sites of changed packages and returns an "
        "OccurrenceManifest, then each row is marked api_status removed/kept/unknown "
        "against the package's API at both versions."
    ),
}


@dataclass
class OrchestratorToolContext:
    board: Blackboard
    tracker: BudgetTracker
    callbacks: list[BaseCallbackHandler] | None = None
    retriever: str = RETRIEVER_CODEQL
    #: Deterministic re-scan of the patched tree after a successful apply; None
    #: when the reviewer in use has no cheap re-run (the agent).
    rescan: Callable[[Blackboard], dict[str, Any]] | None = None
    _reviewer_failed_for_wave: int | None = None

    def _check_llm_budget(self) -> None:
        if self.tracker.check_llm_budget():
            raise BudgetExceeded("llm_calls", limits=self.tracker.limits, board=self.board)

    def read_blackboard_status(self) -> dict[str, Any]:
        """Return wave, manifest coverage, proposed patches, and last review/test snapshot."""
        self._check_llm_budget()
        return {"status": "ok", "blackboard": _board_summary(self.board)}

    def apply_approved_patches(self) -> dict[str, Any]:
        """Apply the current ProposedPatchBatch to the target repo (orchestrator after patch review).

        With the CodeQL reviewer a successful apply re-scans the patched tree and
        replaces the manifest; `rescan.remaining_removed` counts the `removed`
        members still in the code and `rescan.removed_members` names them.
        """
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
        applied = sum(1 for r in report.results if r.status == "applied")
        response = {
            "status": "ok",
            "applied": applied,
            "failed": failed,
            "skipped": sum(1 for r in report.results if r.status == "skipped"),
            "errors": errors,
        }
        if applied > 0 and self.board.reviewed_manifest is None:
            # The tree changes from here on; whatever the reviewer finds later (a rescan
            # or a re-run agent) describes the patched code, not the migration problem.
            self.board.reviewed_manifest = self.board.manifest
        if self.rescan is not None and applied > 0 and failed == 0:
            response["rescan"] = self._rescan_patched_tree()
        return response

    def _rescan_patched_tree(self) -> dict[str, Any]:
        try:
            rescan = self.rescan(self.board)
        except Exception as exc:  # the apply itself succeeded; the manifest just stays as it was
            return {"status": "error", "message": str(exc)}
        self.board.remaining_removed = rescan.get("remaining_removed")
        remaining = rescan.get("remaining_removed") or 0
        if remaining:
            self.board.fixer_directives = "\n".join(
                [f"{remaining} removed member(s) still used after apply; patch them:"]
                + list(rescan.get("removed_members", []))
            )
        return rescan

    def run_tests_after_apply(self) -> dict[str, Any]:
        """Run migration tests on the target repo and set fixer_directives when tests fail."""
        self._check_llm_budget()
        snapshot = run_migration_tests(self.board)
        if not snapshot.passed:
            self.board.fixer_directives = format_test_failures_as_directives(snapshot)
        return build_test_run_tool_response(snapshot)

    def run_code_reviewer(self, orchestrator_instructions: str = "") -> dict[str, Any]:
        """Locate call sites of the changed packages and merge the OccurrenceManifest onto the blackboard."""
        self._check_llm_budget()
        if self.retriever == RETRIEVER_CODEQL:
            try:
                return invoke_codeql_code_reviewer(self.board)
            except Exception as exc:
                return subagent_error_from_exception(CODEQL_REVIEWER_NAME, exc)
        try:
            response = invoke_code_reviewer(
                self.board,
                self.tracker,
                orchestrator_instructions=orchestrator_instructions or None,
                callbacks=self.callbacks,
            )
        except Exception as exc:
            return subagent_error_from_exception(CODE_REVIEWER_AGENT_NAME, exc)
        # The agent's rows get the same API-status judgement as CodeQL's, so the
        # orchestrator and fixer read one vocabulary whichever reviewer ran.
        annotation = annotate_blackboard_manifest(self.board)
        return {**response, **review_response(self.board, CODE_REVIEWER_AGENT_NAME, annotation)}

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
        """Run patch-reviewer-agent from the current blackboard (built-in task JSON)."""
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
            return invoke_patch_reviewer(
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


def build_orchestrator_tools(
    board: Blackboard,
    tracker: BudgetTracker,
    callbacks: list[BaseCallbackHandler] | None = None,
    retriever: str | None = None,
) -> list[StructuredTool]:
    """Tools bound to a single run's blackboard and budget tracker."""
    chosen = resolve_code_retriever(retriever)
    ctx = OrchestratorToolContext(
        board=board,
        tracker=tracker,
        callbacks=callbacks,
        retriever=chosen,
        rescan=rescan_after_apply if chosen == RETRIEVER_CODEQL else None,
    )
    return [
        StructuredTool.from_function(ctx.read_blackboard_status),
        StructuredTool.from_function(
            ctx.run_code_reviewer, description=RUN_CODE_REVIEWER_DESCRIPTIONS[chosen]
        ),
        StructuredTool.from_function(ctx.run_web_search),
        StructuredTool.from_function(ctx.run_fixer),
        StructuredTool.from_function(ctx.run_patch_reviewer),
        StructuredTool.from_function(ctx.apply_approved_patches),
        StructuredTool.from_function(ctx.run_tests_after_apply),
    ]
