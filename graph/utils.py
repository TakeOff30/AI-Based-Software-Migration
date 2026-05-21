"""Graph helpers: deterministic apply/test for the orchestrator (no LLM)."""

from __future__ import annotations

import re
from typing import Any

from models import Blackboard, ExecutionReport, FilePatch, MigrationPlan, ProposedPatchBatch
from models.migration_validator import TestFailure
from models.testing import TestRunSnapshot
from tools import execution

from .migration_executor_node import execute_migration_node
from .migration_validator_node import _infer_test_counts, _tests_green

_TEST_TAIL_LINES = 2500
_REPORT_RAW_MAX_LINES = 150


def _report_raw_tail(raw_output: str, max_lines: int = _REPORT_RAW_MAX_LINES) -> str:
    lines = raw_output.splitlines()
    if len(lines) <= max_lines:
        return raw_output
    return "\n".join(lines[-max_lines:])


def proposed_batch_to_migration_plan(batch: ProposedPatchBatch) -> MigrationPlan:
    patches = [
        FilePatch(
            file_path=p.file_path,
            unified_diff=p.unified_diff,
            occurrences_addressed=p.occurrence_ids,
            rationale=p.rationale,
        )
        for p in batch.patches
    ]
    return MigrationPlan(
        patches=patches,
        iteration=batch.wave_id,
        api_mappings=batch.api_mappings,
    )


def apply_proposed_batch(board: Blackboard) -> ExecutionReport:
    """Apply ``board.proposed`` after patch review approval."""
    if board.proposed is None:
        return ExecutionReport(results=[], iteration=board.wave)
    if board.last_review is None or board.last_review.batch_decision != "approve":
        raise ValueError("Cannot apply patches before patch-reviewer approval.")

    plan = proposed_batch_to_migration_plan(board.proposed)
    from models.pipeline_state import PipelineState

    pseudo = PipelineState(migration_spec=board.spec, migration_plan=plan)
    out = execute_migration_node(pseudo)
    report = out["execution_report"]
    board.last_apply = report
    return report


def build_test_run_snapshot(test_result: dict[str, Any]) -> TestRunSnapshot:
    if test_result.get("status") != "success":
        return TestRunSnapshot(
            status="error",
            passed=False,
            raw_output_tail=str(test_result.get("message", test_result))[:80_000],
        )
    if test_result.get("timed_out"):
        return TestRunSnapshot(
            status="timeout",
            passed=False,
            raw_output_tail=_report_raw_tail(test_result.get("raw_output") or ""),
        )
    raw = test_result.get("raw_output") or ""
    total, passed_n, failed_n = _infer_test_counts(raw)
    passed = _tests_green(test_result)
    status: str = "success" if passed else "failure"
    return TestRunSnapshot(
        status=status,  # type: ignore[arg-type]
        passed=passed,
        failures=[],
        raw_output_tail=_report_raw_tail(raw),
        total_tests=total,
        passed_tests=passed_n,
        failed_tests=failed_n,
    )


def run_migration_tests(board: Blackboard) -> TestRunSnapshot:
    spec = board.spec
    test_result = execution.run_tests(
        spec.test_command,
        str(spec.target_repo_path),
        timeout_seconds=120,
        truncate_tail_lines=_TEST_TAIL_LINES,
    )
    if not isinstance(test_result, dict):
        snapshot = TestRunSnapshot(status="error", passed=False, raw_output_tail=str(test_result))
    else:
        snapshot = build_test_run_snapshot(test_result)
        if not snapshot.passed and not snapshot.failures:
            snapshot = snapshot.model_copy(
                update={
                    "failures": parse_test_failures_from_raw(snapshot.raw_output_tail),
                }
            )
    board.last_test = snapshot
    return snapshot


def format_test_failures_as_directives(snapshot: TestRunSnapshot) -> str:
    if snapshot.passed:
        return ""
    parts: list[str] = []
    if snapshot.raw_output_tail.strip():
        parts.append(f"Test output tail:\n{snapshot.raw_output_tail[-4000:]}")
    for failure in snapshot.failures:
        line = f"{failure.error_type}: {failure.error_message}"
        if failure.suggested_fix:
            line += f" | suggested_fix: {failure.suggested_fix}"
        if failure.files_to_inspect:
            line += f" | files_to_inspect: {', '.join(failure.files_to_inspect)}"
        parts.append(line)
    if not parts and snapshot.failed_tests:
        parts.append(f"{snapshot.failed_tests} test(s) failed.")
    return "\n".join(parts) if parts else "Tests failed; inspect last_test.raw_output_tail."


def parse_test_failures_from_raw(raw_output: str) -> list[TestFailure]:
    """Best-effort pytest failure extraction without an LLM."""
    failures: list[TestFailure] = []
    blocks = re.split(r"\n=+ FAILURES =+\n", raw_output)
    if len(blocks) < 2:
        return failures
    body = blocks[-1]
    for chunk in re.split(r"\n_{5,}\n", body):
        chunk = chunk.strip()
        if not chunk:
            continue
        first_line = chunk.splitlines()[0] if chunk else ""
        test_id = first_line.split()[0] if first_line else None
        error_type = "AssertionError"
        error_message = chunk[:500]
        if "Error" in chunk or "Exception" in chunk:
            for line in chunk.splitlines():
                if ":" in line and ("Error" in line or "Exception" in line):
                    error_type = line.split(":", 1)[0].strip().split()[-1]
                    break
        failures.append(
            TestFailure(
                test_id=test_id,
                error_type=error_type,
                error_message=error_message,
                traceback=chunk,
            )
        )
    return failures[:20]
