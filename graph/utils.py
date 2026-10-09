"""Graph helpers: deterministic apply/test for the orchestrator (no LLM)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from graph.test_edit_gate import TestEditGate
from models import Blackboard, ExecutionReport, PatchResult, ProposedPatch
from models.testing import TestFailure, TestRunSnapshot
from models.input_layer import MigrationSpec
from tools import diff_tools, execution, write_tools
from utils.budget_tracker import BudgetTracker
from utils.pipeline_callbacks import emit_test_run

_TEST_TAIL_LINES = 2500
_REPORT_RAW_MAX_LINES = 150
_ORCHESTRATOR_OUTPUT_TAIL_CHARS = 1500


def _report_raw_tail(raw_output: str, max_lines: int = _REPORT_RAW_MAX_LINES) -> str:
    lines = raw_output.splitlines()
    if len(lines) <= max_lines:
        return raw_output
    return "\n".join(lines[-max_lines:])


def _resolve_patch_path(file_path: str, target_root: Path, source_root: Path) -> Path:
    normalized = file_path.replace("\\", "/")
    candidate = Path(file_path).expanduser()

    if not candidate.is_absolute():
        source_prefix_rel = "workspace/repos/source/"
        target_prefix_rel = "workspace/repos/target/"
        if normalized.startswith(target_prefix_rel):
            suffix = normalized[len(target_prefix_rel) :]
            return (target_root.parent / suffix).resolve()
        if normalized.startswith(source_prefix_rel):
            suffix = normalized[len(source_prefix_rel) :]
            return (source_root.parent / suffix).resolve()
        return (target_root / candidate).resolve()

    resolved_candidate = candidate.resolve()
    try:
        resolved_candidate.relative_to(target_root)
        return resolved_candidate
    except ValueError:
        pass
    try:
        resolved_candidate.relative_to(source_root)
        return resolved_candidate
    except ValueError:
        pass

    source_prefix = "/workspace/repos/source/"
    target_prefix = "/workspace/repos/target/"
    if normalized.startswith(target_prefix):
        suffix = normalized[len(target_prefix) :]
        return (target_root.parent / suffix).resolve()
    if normalized.startswith(source_prefix):
        suffix = normalized[len(source_prefix) :]
        return (source_root.parent / suffix).resolve()
    return resolved_candidate


def _apply_patch(
    patch: ProposedPatch,
    *,
    spec: MigrationSpec,
    source_root: Path,
    target_root: Path,
) -> PatchResult:
    file_path = str(patch.file_path)
    resolved_path = _resolve_patch_path(file_path, target_root, source_root)
    effective_file_path = str(resolved_path)

    try:
        resolved_path.relative_to(source_root)
        return PatchResult(
            file_path=effective_file_path,
            status="skipped",
            error="Skipped path inside source repository.",
        )
    except ValueError:
        pass

    try:
        resolved_path.relative_to(target_root)
    except ValueError:
        return PatchResult(
            file_path=effective_file_path,
            status="failed",
            error="Refused to write outside target repository.",
        )

    write_tools.ensure_directory(str(resolved_path.parent))

    if not patch.unified_diff:
        return PatchResult(
            file_path=effective_file_path,
            status="failed",
            error="Patch has empty unified_diff.",
        )

    tool_result = diff_tools.apply_diff(
        effective_file_path,
        patch.unified_diff,
        str(spec.source_repo_path),
    )
    if tool_result.get("status") == "success":
        bytes_written = resolved_path.stat().st_size if resolved_path.exists() else None
        return PatchResult(
            file_path=effective_file_path,
            status="applied",
            bytes_written=bytes_written,
        )
    return PatchResult(
        file_path=effective_file_path,
        status="failed",
        error=tool_result.get("message", "Unknown apply_diff error."),
    )


def apply_proposed_batch(board: Blackboard, *, allow_revise: bool = False) -> ExecutionReport:
    """Apply ``board.proposed`` after patch review approval (or when ``allow_revise``).

    Every patch passes the ``TestEditGate``: test files are refused or oracle-checked
    according to ``spec.test_edit_policy``, and each verdict lands in ``board.test_edit_log``.
    """
    if board.proposed is None:
        return ExecutionReport(results=[], iteration=board.wave)
    if not allow_revise and (
        board.last_review is None or board.last_review.batch_decision != "approve"
    ):
        raise ValueError("Cannot apply patches before patch-reviewer approval.")

    spec = board.spec
    source_root = spec.source_repo_path.resolve()
    target_root = spec.target_repo_path.resolve()
    gate = TestEditGate(spec, wave=board.proposed.wave_id)
    results = [
        gate.guard(
            _resolve_patch_path(str(patch.file_path), target_root, source_root),
            patch.unified_diff,
            lambda patch=patch: _apply_patch(patch, spec=spec, source_root=source_root, target_root=target_root),
        )
        for patch in board.proposed.patches
    ]
    board.test_edit_log.extend(gate.records)
    report = ExecutionReport(results=results, iteration=board.proposed.wave_id)
    board.last_apply = report
    return report


def _infer_collection_errors(raw_output: str) -> int:
    if not raw_output.strip():
        return 0
    tail = raw_output[-16000:]
    collected = re.search(
        r"collected\s+(\d+)\s+items\s*/\s*(\d+)\s+errors?",
        tail,
        flags=re.IGNORECASE,
    )
    if collected and int(collected.group(1)) == 0:
        return int(collected.group(2))
    interrupted = re.search(
        r"Interrupted:\s*(\d+)\s+errors?\s+during\s+collection",
        tail,
        flags=re.IGNORECASE,
    )
    if interrupted:
        return int(interrupted.group(1))
    return len(re.findall(r"ERROR collecting", tail, flags=re.IGNORECASE))


def _infer_test_counts(raw_output: str) -> tuple[int, int, int]:
    if not raw_output.strip():
        return (0, 0, 0)
    tail = raw_output[-16000:]
    pytest_matches = re.findall(r"(\d+)\s+passed(?:,\s*(\d+)\s+failed)?", tail, flags=re.IGNORECASE)
    if pytest_matches:
        p_s, f_s = pytest_matches[-1]
        passed_n, failed_n = int(p_s), int(f_s or 0)
        return (passed_n + failed_n, passed_n, failed_n)
    failed_only = re.search(r"(\d+)\s+failed(?:,\s*(\d+)\s+passed)?", tail, flags=re.IGNORECASE)
    if failed_only:
        failed_n = int(failed_only.group(1))
        passed_n = int(failed_only.group(2) or 0)
        return (passed_n + failed_n, passed_n, failed_n)
    m = re.search(r"Ran\s+(\d+)\s+tests?", tail, flags=re.IGNORECASE)
    if m and re.search(r"\bOK\b", tail[-800:], flags=re.MULTILINE):
        n = int(m.group(1))
        return (n, n, 0)
    return (0, 0, 0)


def _infer_failure_kind(
    *,
    snapshot_status: str,
    passed: bool,
    timed_out: bool,
    total_tests: int,
    failed_tests: int,
    collection_errors: int,
) -> str:
    if passed:
        return "none"
    if timed_out or snapshot_status == "timeout":
        return "timeout"
    if snapshot_status == "error":
        return "error"
    if collection_errors > 0 and total_tests == 0:
        return "collection"
    if failed_tests > 0 or total_tests > 0:
        return "test_failure"
    if collection_errors > 0:
        return "collection"
    return "test_failure"


def _tests_green(test_result: dict[str, Any]) -> bool:
    return (
        test_result.get("status") == "success"
        and test_result.get("passed") is True
        and not test_result.get("timed_out")
    )


def build_test_run_snapshot(test_result: dict[str, Any]) -> TestRunSnapshot:
    if test_result.get("status") != "success":
        return TestRunSnapshot(
            status="error",
            passed=False,
            failure_kind="error",
            raw_output_tail=str(test_result.get("message", test_result))[:80_000],
        )
    if test_result.get("timed_out"):
        return TestRunSnapshot(
            status="timeout",
            passed=False,
            failure_kind="timeout",
            raw_output_tail=_report_raw_tail(test_result.get("raw_output") or ""),
        )
    raw = test_result.get("raw_output") or ""
    total, passed_n, failed_n = _infer_test_counts(raw)
    collection_errors = _infer_collection_errors(raw)
    passed = _tests_green(test_result)
    status: str = "success" if passed else "failure"
    failure_kind = _infer_failure_kind(
        snapshot_status=status,
        passed=passed,
        timed_out=bool(test_result.get("timed_out")),
        total_tests=total,
        failed_tests=failed_n,
        collection_errors=collection_errors,
    )
    return TestRunSnapshot(
        status=status,  # type: ignore[arg-type]
        passed=passed,
        failures=[],
        raw_output_tail=_report_raw_tail(raw),
        total_tests=total,
        passed_tests=passed_n,
        failed_tests=failed_n,
        collection_errors=collection_errors,
        failure_kind=failure_kind,  # type: ignore[arg-type]
    )


def build_test_run_summary(snapshot: TestRunSnapshot) -> str:
    if snapshot.passed:
        if snapshot.total_tests:
            return f"All {snapshot.total_tests} test(s) passed."
        return "Tests passed."
    if snapshot.failure_kind == "collection":
        return (
            f"pytest failed during collection ({snapshot.collection_errors} error(s)); "
            "0 tests executed."
        )
    if snapshot.failure_kind == "timeout":
        return "Test run timed out."
    if snapshot.failure_kind == "error":
        return "Test command failed to run."
    if snapshot.failed_tests:
        return f"{snapshot.failed_tests} of {snapshot.total_tests} test(s) failed."
    if snapshot.total_tests == 0:
        return "Tests did not pass; no tests were executed (see output_tail)."
    return "Tests did not pass."


def build_test_run_tool_response(snapshot: TestRunSnapshot) -> dict[str, Any]:
    response: dict[str, Any] = {
        "status": "ok",
        "passed": snapshot.passed,
        "total_tests": snapshot.total_tests,
        "failed_tests": snapshot.failed_tests,
        "collection_errors": snapshot.collection_errors,
        "failure_kind": snapshot.failure_kind,
        "summary": build_test_run_summary(snapshot),
        "next_action": None if snapshot.passed else "run_fixer",
    }
    if not snapshot.passed and snapshot.raw_output_tail.strip():
        response["output_tail"] = snapshot.raw_output_tail[-_ORCHESTRATOR_OUTPUT_TAIL_CHARS:]
    return response


def _build_apply_report_response(report: ExecutionReport) -> tuple[dict[str, Any], list[dict[str, str]]]:
    errors = [
        {"file_path": r.file_path, "error": r.error}
        for r in report.results
        if r.status == "failed" and r.error
    ]
    return (
        {
            "applied": sum(1 for r in report.results if r.status == "applied"),
            "failed": sum(1 for r in report.results if r.status == "failed"),
            "skipped": sum(1 for r in report.results if r.status == "skipped"),
            "rejected": sum(1 for r in report.results if r.status == "rejected"),
            "errors": errors,
        },
        errors,
    )


def _format_apply_errors_as_directives(errors: list[dict[str, str]]) -> str:
    if not errors:
        return "Patch apply failed."
    lines = [
        f"Patch apply failed for {item['file_path']}: {item['error']}"
        for item in errors
    ]
    return "\n".join(lines)


def _format_rejections_as_directives(report: ExecutionReport) -> str | None:
    rejected = [r.error for r in report.results if r.status == "rejected" and r.error]
    return "\n".join(rejected) if rejected else None


def _oracle_check_payload(board: Blackboard, report: ExecutionReport) -> dict[str, Any]:
    return {
        "policy": board.spec.test_edit_policy,
        "accepted": [
            r.file_path for r in board.test_edit_log if r.wave == report.iteration and r.verdict == "accepted"
        ],
        "rejected": [
            {"file_path": r.file_path, "reason": r.error} for r in report.results if r.status == "rejected"
        ],
    }


def apply_approved_batch_and_run_tests(
    board: Blackboard,
    rescan: Callable[[Blackboard], dict[str, Any]] | None = None,
    *,
    allow_revise: bool = False,
) -> dict[str, Any]:
    """
    Apply the current approved ProposedPatchBatch, then run migration tests when apply succeeds.

    When `rescan` is given it runs on the patched tree before the tests: the
    scan is the only check that does not depend on the suite, so `removed`
    members still in the code are reported even when the tests pass.

    Sets ``board.fixer_directives`` on apply, rescan or test failure, and when the
    test-edit gate refused or reverted a test file. Returns a structured response for
    the orchestrator with apply stats, optional test results, ``oracle_check`` and
    ``next_action``.
    """
    try:
        report = apply_proposed_batch(board, allow_revise=allow_revise)
    except ValueError as exc:
        return {"status": "error", "message": str(exc), "next_action": None}

    apply_payload, errors = _build_apply_report_response(report)
    rejections = _format_rejections_as_directives(report)
    if apply_payload["failed"] > 0:
        board.fixer_directives = "\n".join(filter(None, [_format_apply_errors_as_directives(errors), rejections]))
        return {
            "status": "ok",
            "apply": apply_payload,
            "tests_ran": False,
            "next_action": "run_fixer",
        }

    if apply_payload["applied"] > 0 and board.reviewed_manifest is None:
        # The tree changes from here on; any later scan describes the patched
        # code, not the migration problem metrics are scored against.
        board.reviewed_manifest = board.manifest
    rescan_payload = _rescan_patched_tree(board, rescan) if rescan and apply_payload["applied"] else None

    snapshot = run_migration_tests(board)
    emit_test_run(snapshot)
    if not snapshot.passed:
        board.fixer_directives = format_test_failures_as_directives(snapshot)

    response: dict[str, Any] = {
        "status": "ok",
        "apply": apply_payload,
        "tests_ran": True,
        **build_test_run_tool_response(snapshot),
    }
    if rescan_payload is not None:
        response["rescan"] = rescan_payload
        if snapshot.passed and (rescan_payload.get("remaining_removed") or 0):
            response["next_action"] = "run_fixer"
    if rejections:
        # The rejected test files are back to their pre-apply content; the tests above ran on that tree.
        pending = board.fixer_directives if not snapshot.passed or board.remaining_removed else None
        board.fixer_directives = "\n\n".join(filter(None, [rejections, pending]))
        response["oracle_check"] = _oracle_check_payload(board, report)
        response["next_action"] = "run_fixer"
    return response


def _same_file(patch_path: str, review_path: str) -> bool:
    patch, review = Path(patch_path).as_posix(), Path(review_path).as_posix()
    return patch == review or patch.endswith("/" + review.lstrip("/"))


def split_reviewed_patches(board: Blackboard) -> tuple[list[ProposedPatch], list[ProposedPatch]]:
    """(approved, sent back) patches of the last review, matched to its items by file.

    A patch the review does not name, or names as `revise`, is sent back.
    """
    review = board.last_review
    patches = list(board.proposed.patches) if board.proposed else []
    if review is None:
        return [], patches
    approved_files = [item.file_path for item in review.items if item.decision == "approve"]
    revised_files = [item.file_path for item in review.items if item.decision == "revise"]
    approved = [
        patch for patch in patches
        if any(_same_file(patch.file_path, f) for f in approved_files)
        and not any(_same_file(patch.file_path, f) for f in revised_files)
    ]
    return approved, [patch for patch in patches if patch not in approved]


def apply_approved_part_and_run_tests(
    board: Blackboard,
    rescan: Callable[[Blackboard], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """After a `revise` review, apply the files it approved and test; None when it approved none.

    Without this a large substitution never lands anything: every partial batch has some
    file the reviewer rightly sends back. The sent-back patches stay the proposed batch (the
    next fixer round starts from them) and the directives keep the reviewer's instructions
    next to any test failures.
    """
    if board.proposed is None or board.last_review is None or board.last_review.batch_decision != "revise":
        return None
    approved, sent_back = split_reviewed_patches(board)
    if not approved:
        return None
    batch = board.proposed
    review_directives = board.fixer_directives
    board.proposed = batch.model_copy(update={"patches": approved})
    response = apply_approved_batch_and_run_tests(board, rescan, allow_revise=True)
    board.proposed = batch.model_copy(update={"patches": sent_back})
    later = board.fixer_directives if board.fixer_directives != review_directives else None
    board.fixer_directives = "\n\n".join(part for part in (review_directives, later) if part) or None
    response["applied_files"] = [patch.file_path for patch in approved]
    response["sent_back_files"] = [patch.file_path for patch in sent_back]
    response["next_action"] = "run_fixer"
    return response


def _rescan_patched_tree(
    board: Blackboard, rescan: Callable[[Blackboard], dict[str, Any]]
) -> dict[str, Any]:
    """Re-scan after a successful apply; failures never fail the apply."""
    try:
        payload = rescan(board)
    except Exception as exc:  # the patches are already on disk
        return {"status": "error", "message": str(exc)}
    board.remaining_removed = payload.get("remaining_removed")
    remaining = payload.get("remaining_removed") or 0
    if remaining:
        board.fixer_directives = "\n".join(
            [f"{remaining} removed member(s) still used after apply; patch them:"]
            + list(payload.get("removed_members", []))
        )
    return payload


def run_budget_exhaustion_fallback(board: Blackboard, tracker: BudgetTracker) -> bool:
    """
    When the fixer iteration budget is exhausted but patch review is still ``revise``,
    apply the latest proposed batch once and run tests.

    Returns True when tests pass after this fallback apply.
    """
    if board.proposed is None or not board.proposed.patches:
        return False
    review = board.last_review
    if review is None or review.batch_decision != "revise":
        return False
    if tracker.check_fixer_budget() is None:
        return False

    try:
        apply_proposed_batch(board, allow_revise=True)
        board.review_bypassed = True
    except ValueError:
        return False

    snapshot = run_migration_tests(board)
    return snapshot.passed


def run_migration_tests(board: Blackboard) -> TestRunSnapshot:
    spec = board.spec
    test_result = execution.run_tests(
        spec.round_test_command or spec.test_command,
        str(spec.target_repo_path),
        timeout_seconds=spec.test_timeout_s,
        truncate_tail_lines=_TEST_TAIL_LINES,
    )
    if not isinstance(test_result, dict):
        snapshot = TestRunSnapshot(status="error", passed=False, raw_output_tail=str(test_result))
    else:
        snapshot = build_test_run_snapshot(test_result)
        if not snapshot.passed and not snapshot.failures:
            failures = parse_test_failures_from_raw(snapshot.raw_output_tail)
            if not failures:
                failures = parse_collection_failures_from_raw(snapshot.raw_output_tail)
            snapshot = snapshot.model_copy(update={"failures": failures})
    board.last_test = snapshot
    return snapshot


def format_test_failures_as_directives(snapshot: TestRunSnapshot) -> str:
    if snapshot.passed:
        return ""
    parts: list[str] = []
    if snapshot.failure_kind == "collection" and snapshot.collection_errors:
        parts.append(
            f"pytest collection failed with {snapshot.collection_errors} error(s); "
            "0 tests executed."
        )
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


def parse_collection_failures_from_raw(raw_output: str) -> list[TestFailure]:
    failures: list[TestFailure] = []
    error_blocks = re.split(r"\n=+ ERRORS =+\n", raw_output)
    if len(error_blocks) < 2:
        return failures
    body = error_blocks[-1].split("= short test summary info =")[0]
    for chunk in re.split(r"\n_{5,}\n", body):
        chunk = chunk.strip()
        if not chunk or "ERROR collecting" not in chunk:
            continue
        first_line = chunk.splitlines()[0] if chunk else ""
        test_id = None
        match = re.search(r"ERROR collecting\s+(\S+)", first_line, flags=re.IGNORECASE)
        if match:
            test_id = match.group(1)
        error_type = "CollectionError"
        error_message = chunk[:500]
        for line in chunk.splitlines():
            if ":" in line and ("Error" in line or "Exception" in line):
                error_type = line.split(":", 1)[0].strip().split()[-1]
                error_message = line.split(":", 1)[1].strip()[:500]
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
