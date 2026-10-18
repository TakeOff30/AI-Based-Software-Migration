"""Graph helpers: deterministic apply/test for the orchestrator (no LLM)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from graph import surefire_output
from graph.test_edit_gate import TestEditGate
from graph.test_feedback import (
    failure_tail,
    is_library_frame,
    short_traceback,
    split_test_output,
    stopped_early,
    summary_ids,
)
from models import Blackboard, ExecutionReport, PatchResult, ProposedPatch, RoundProgress
from models.testing import OracleRun, TestFailure, TestRunSnapshot
from models.input_layer import MigrationSpec
from tools import diff_tools, execution, write_tools
from utils.budget_tracker import BudgetTracker
from utils.pipeline_callbacks import emit_test_run

_REPORT_RAW_MAX_LINES = 150
_ORCHESTRATOR_OUTPUT_TAIL_CHARS = 1500
#: Distinct failures that carry a short traceback in the fixer's task.
_TRACEBACK_FAILURES = 3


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

    if stand_in := _java_stand_in(resolved_path.relative_to(target_root), patch.unified_diff, spec):
        return PatchResult(file_path=effective_file_path, status="rejected", error=stand_in)

    write_tools.ensure_directory(str(resolved_path.parent))

    if not patch.unified_diff:
        return PatchResult(
            file_path=effective_file_path,
            status="failed",
            error="Patch has empty unified_diff.",
        )

    created = not resolved_path.exists() and _creates_file(patch.unified_diff)
    if created:
        resolved_path.touch()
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
    if created:
        resolved_path.unlink(missing_ok=True)
    return PatchResult(
        file_path=effective_file_path,
        status="failed",
        error=tool_result.get("message", "Unknown apply_diff error."),
    )


def _java_stand_in(relative: Path, unified_diff: str, spec: MigrationSpec) -> str | None:
    """Why a Maven patch re-creates a removed library (a class in its package), or None."""
    if spec.ecosystem != "maven" or spec.migration_type != "substitution" or relative.suffix != ".java":
        return None
    path = "/" + relative.as_posix()
    added = [line[1:] for line in unified_diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
    for root in spec.scan_prefixes:
        declared = re.compile(rf"^\s*package\s+{re.escape(root)}(\.|\s*;)")
        if f"/{root.replace('.', '/')}/" in path or any(declared.match(line) for line in added):
            return (
                f"library stand-in: {relative.as_posix()} puts a class in {root}, the package of a library this "
                "migration removes. Migrate the callers to the target library instead; a copy of the old API is no fix."
            )
    return None


def _creates_file(unified_diff: str) -> bool:
    """A diff against an empty file: every hunk starts at old line 0."""
    hunks = [line for line in unified_diff.splitlines() if line.startswith("@@")]
    return bool(hunks) and all(line.startswith("@@ -0,0 ") for line in hunks)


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
    """From the whole output: with many errors the `ERROR collecting` sections run far above the tail."""
    if not raw_output.strip():
        return 0
    collected = re.search(
        r"collected\s+(\d+)\s+items\s*/\s*(\d+)\s+errors?",
        raw_output,
        flags=re.IGNORECASE,
    )
    if collected and int(collected.group(1)) == 0:
        return int(collected.group(2))
    interrupted = re.search(
        r"Interrupted:\s*(\d+)\s+errors?\s+during\s+collection",
        raw_output,
        flags=re.IGNORECASE,
    )
    if interrupted:
        return int(interrupted.group(1))
    sections = len(re.findall(r"ERROR collecting", raw_output, flags=re.IGNORECASE))
    # pytest stops before collecting anything when a conftest does not import.
    return sections or int("ImportError while loading conftest" in raw_output)


#: Where the case-study images mount the tree; javac reports paths under it.
_MAVEN_WORKDIR = "/app"

_RE_PYTEST_COUNT = re.compile(r"(\d+)\s+(passed|failed)\b", re.IGNORECASE)


_RE_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in [\d.]+s$", re.MULTILINE)
_RE_UNITTEST_FAILED = re.compile(r"^FAILED \(([^)]*)\)$", re.MULTILINE)
_RE_UNITTEST_COUNT = re.compile(r"(failures|errors|unexpected successes)=(\d+)")


def _infer_unittest_counts(tail: str) -> tuple[int, int, int] | None:
    """unittest ends with ``Ran N tests in Xs`` then ``OK`` or ``FAILED (failures=a, errors=b, ...)``."""
    ran = list(_RE_UNITTEST_RAN.finditer(tail))
    if not ran:
        return None
    total = int(ran[-1].group(1))
    result = _RE_UNITTEST_FAILED.search(tail, ran[-1].end())
    if result is None:
        return None
    failed = sum(int(n) for _, n in _RE_UNITTEST_COUNT.findall(result.group(1)))
    return (total, total - failed, failed)


def _infer_test_counts(raw_output: str) -> tuple[int, int, int]:
    if not raw_output.strip():
        return (0, 0, 0)
    tail = raw_output[-16000:]
    unittest_counts = _infer_unittest_counts(tail)
    if unittest_counts is not None:
        return unittest_counts
    # pytest's final line lists counts in any order: "30 failed, 414 passed, 12 errors in 23.7s".
    summary = next((line for line in reversed(tail.splitlines()) if _RE_PYTEST_COUNT.search(line)), None)
    if summary is not None:
        counts = {kind.lower(): int(n) for n, kind in _RE_PYTEST_COUNT.findall(summary)}
        passed_n, failed_n = counts.get("passed", 0), counts.get("failed", 0)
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
    oracle_output, suite = split_test_output(raw)
    if surefire_output.is_maven_output(suite):
        return _maven_snapshot(test_result, raw, oracle_output, suite)
    total, passed_n, failed_n = _infer_test_counts(suite)
    collection_errors = _infer_collection_errors(suite)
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
    failures: list[TestFailure] = []
    if not passed:
        # From the whole output: a long short-summary list pushes the FAILURES section out of the tail.
        failures = (
            parse_test_failures_from_raw(suite)
            or parse_collection_failures_from_raw(suite)
            or parse_unittest_failures_from_raw(suite)
            or parse_uncaught_traceback_from_raw(suite)
        )
    return TestRunSnapshot(
        status=status,  # type: ignore[arg-type]
        passed=passed,
        failures=failures,
        raw_output_tail=_report_raw_tail(raw),
        feedback_tail=failure_tail(suite),
        total_tests=total,
        passed_tests=passed_n,
        failed_tests=failed_n,
        collection_errors=collection_errors,
        failure_kind=failure_kind,  # type: ignore[arg-type]
        oracle=_oracle_run(oracle_output) if oracle_output is not None else None,
        stopped_early=stopped_early(suite),
    )


_RE_PYTEST_ERRORS = re.compile(r"(\d+)\s+errors?\b", re.IGNORECASE)
_RE_REPORT_HEADER = re.compile(r"(?:^|\n)=+ (?:ERRORS|FAILURES) =+\n")
_RE_ERROR_TITLE = re.compile(r"^ERROR (?:at (?:setup|teardown) of|collecting) ")


def _maven_counts(output: str) -> tuple[int, int, int]:
    """(total, passed, failed) of a Surefire summary; skipped tests are left out, as pytest leaves them out."""
    run, failures, _, skipped = surefire_output.summary_counts(output) or (0, 0, 0, 0)
    total = run - skipped
    failed = failures + surefire_output.test_errors(output)
    return total, total - failed, failed


def _maven_snapshot(test_result: dict[str, Any], raw: str, oracle_output: str | None, suite: str) -> TestRunSnapshot:
    """A Maven round: Surefire counts, javac errors as build (collection) failures, failing tests with project frames."""
    total, passed_n, failed_n = _maven_counts(suite)
    passed = _tests_green(test_result)
    failures = [] if passed else surefire_output.test_failures(suite, workdir=_MAVEN_WORKDIR)
    build_errors = sum(1 for failure in failures if failure.error_type == "CompilationError")
    failure_kind = _infer_failure_kind(
        snapshot_status="success" if passed else "failure", passed=passed, timed_out=False,
        total_tests=total, failed_tests=failed_n, collection_errors=build_errors,
    )
    return TestRunSnapshot(
        status="success" if passed else "failure",  # type: ignore[arg-type]
        passed=passed,
        failures=failures,
        raw_output_tail=_report_raw_tail(raw),
        feedback_tail=surefire_output.feedback_tail(suite),
        total_tests=total,
        passed_tests=passed_n,
        failed_tests=failed_n,
        collection_errors=build_errors,
        failure_kind=failure_kind,  # type: ignore[arg-type]
        oracle=_oracle_run(oracle_output) if oracle_output is not None else None,
        build_tool="maven",
    )


def _oracle_run(output: str) -> OracleRun:
    """The oracle's run: counts, failing test ids in output order, and each failure parsed."""
    if surefire_output.is_maven_output(output):
        _, passed_n, failed_n = _maven_counts(output)
        failures = surefire_output.test_failures(output, workdir=_MAVEN_WORKDIR)
        return OracleRun(passed=passed_n, failed=failed_n, failures=failures,
                         failing_ids=[failure.test_id for failure in failures if failure.test_id])
    _, passed_n, failed_n = _infer_test_counts(output)
    summary = next((line for line in reversed(output.splitlines()) if _RE_PYTEST_COUNT.search(line) or " error" in line), "")
    errors = sum(int(n) for n in _RE_PYTEST_ERRORS.findall(summary))
    failing_ids = summary_ids(output)
    header = _RE_REPORT_HEADER.search(output)
    failures = [
        _failure_from_section(_RE_ERROR_TITLE.sub("", title), body, default_type="Error")
        for title, body in (_pytest_sections(output[header.end() :]) if header else [])
    ]
    order = {node.rsplit("::", 1)[-1]: index for index, node in enumerate(failing_ids)}
    failures.sort(key=lambda failure: order.get(failure.test_id or "", len(order)))
    return OracleRun(passed=passed_n, failed=failed_n + errors, failing_ids=failing_ids, failures=failures)


def build_test_run_summary(snapshot: TestRunSnapshot) -> str:
    oracle = snapshot.oracle
    lead = f"Oracle: {oracle.passed} of {oracle.passed + oracle.failed} passed. " if oracle is not None else ""
    return lead + _suite_summary(snapshot) + (f" {snapshot.stopped_early}." if snapshot.stopped_early else "")


def _suite_summary(snapshot: TestRunSnapshot) -> str:
    if snapshot.passed:
        if snapshot.total_tests:
            return f"All {snapshot.total_tests} test(s) passed."
        return "Tests passed."
    if snapshot.failure_kind == "collection" and snapshot.build_tool == "maven":
        return f"The build failed: {snapshot.collection_errors} compiler error(s); 0 tests executed."
    if snapshot.failure_kind == "collection":
        return (
            f"pytest failed during collection ({snapshot.collection_errors} error(s)); "
            "0 tests executed."
        )
    if snapshot.failure_kind == "timeout":
        return "Test run timed out."
    if snapshot.failure_kind == "error":
        return "Test command failed to run."
    if snapshot.build_tool == "maven" and snapshot.collection_errors:
        return (f"{snapshot.collection_errors} compiler error(s) kept a module's tests from running; "
                f"{snapshot.total_tests} test(s) ran in the other modules.")
    if snapshot.failed_tests:
        return f"{snapshot.failed_tests} of {snapshot.total_tests} test(s) failed."
    if snapshot.total_tests == 0:
        return "Tests did not pass; no tests were executed (see output_tail)."
    return "Tests did not pass."


def _distinct_failures(
    failures: list[TestFailure], *, message_chars: int, tracebacks: int = 0
) -> list[dict[str, Any]]:
    """One entry per distinct error: 30 tests failing on the same line are one lead, not 30.

    The first `tracebacks` entries carry the repository's frames of their traceback.
    """
    distinct: dict[tuple, dict[str, Any]] = {}
    for failure in failures:
        key = (failure.error_type, failure.error_message, failure.file_path, failure.line_number)
        if key in distinct:
            distinct[key]["tests"] += 1
            continue
        entry: dict[str, Any] = {
            "test_id": failure.test_id,
            "error_type": failure.error_type,
            "error_message": failure.error_message[:message_chars],
            "file_path": failure.file_path,
            "line_number": failure.line_number,
            "tests": 1,
        }
        java_frames = failure.traceback if failure.traceback.startswith("at ") else ""
        if len(distinct) < tracebacks and (traceback := short_traceback(failure.traceback) or java_frames):
            entry["traceback"] = traceback
        distinct[key] = entry
    return list(distinct.values())


def _oracle_payload(oracle: OracleRun) -> dict[str, Any]:
    return {"passed": oracle.passed, "failed": oracle.failed, "failing_ids": oracle.failing_ids}


def summarize_test_snapshot(
    snapshot: TestRunSnapshot | None,
    *,
    max_failures: int = 5,
    message_chars: int = 300,
    tail_chars: int = 4000,
) -> dict[str, Any] | None:
    """Compact test run for subagent prompts: the oracle first, then capped distinct suite failures,
    the top ones with a short traceback, and the suite's short summary as the tail."""
    if snapshot is None:
        return None
    if snapshot.passed:
        return {"passed": True, "summary": build_test_run_summary(snapshot)}
    summary: dict[str, Any] = {
        "passed": False,
        "failure_kind": snapshot.failure_kind,
        "summary": build_test_run_summary(snapshot),
    }
    if snapshot.oracle is not None:
        summary["oracle"] = {
            **_oracle_payload(snapshot.oracle),
            "failures": _distinct_failures(
                snapshot.oracle.failures, message_chars=message_chars, tracebacks=_TRACEBACK_FAILURES
            )[:max_failures],
        }
    summary["failures"] = _distinct_failures(
        snapshot.failures, message_chars=message_chars, tracebacks=_TRACEBACK_FAILURES
    )[:max_failures]
    summary["output_tail"] = (snapshot.feedback_tail or snapshot.raw_output_tail)[-tail_chars:]
    return summary


def _one_line(failure: dict[str, Any]) -> str:
    location = f" ({failure['file_path']}:{failure['line_number']})" if failure.get("file_path") else ""
    return f"{failure['error_type']}: {failure['error_message']}{location}"


def build_test_run_tool_response(snapshot: TestRunSnapshot) -> dict[str, Any]:
    response: dict[str, Any] = {"status": "ok", "passed": snapshot.passed}
    if snapshot.oracle is not None:
        response["oracle"] = _oracle_payload(snapshot.oracle)
    response.update({
        "total_tests": snapshot.total_tests,
        "failed_tests": snapshot.failed_tests,
        "collection_errors": snapshot.collection_errors,
        "failure_kind": snapshot.failure_kind,
        "summary": build_test_run_summary(snapshot),
        "next_action": None if snapshot.passed else "run_fixer",
    })
    if not snapshot.passed:
        top = _distinct_failures(snapshot.failures, message_chars=200)[:3]
        if top:
            response["top_failures"] = [_one_line(failure) for failure in top]
        tail = snapshot.feedback_tail or snapshot.raw_output_tail
        if tail.strip():
            response["output_tail"] = tail[-_ORCHESTRATOR_OUTPUT_TAIL_CHARS:]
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


def _test_edit_gate_payload(board: Blackboard, report: ExecutionReport) -> dict[str, Any]:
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
    the orchestrator with apply stats, optional test results, ``test_edit_gate`` and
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
    rescan_directives = board.fixer_directives if rescan_payload and rescan_payload.get("remaining_removed") else None

    snapshot = run_migration_tests(board)
    if not snapshot.passed:
        board.fixer_directives = "\n\n".join(
            filter(None, [format_test_failures_as_directives(snapshot), rescan_directives])
        )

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
        response["test_edit_gate"] = _test_edit_gate_payload(board, report)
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
    """Run the round's tests on the whole output (counts and failures need all of it) and report the run."""
    spec = board.spec
    test_result = execution.run_tests(
        spec.round_test_command or spec.test_command,
        str(spec.target_repo_path),
        timeout_seconds=spec.test_timeout_s,
        truncate_tail_lines=None,
    )
    if not isinstance(test_result, dict):
        snapshot = TestRunSnapshot(status="error", passed=False, raw_output_tail=str(test_result))
        raw = str(test_result)
    else:
        snapshot = build_test_run_snapshot(test_result)
        raw = str(test_result.get("raw_output") or test_result.get("message") or "")
    board.last_test = snapshot
    if snapshot.oracle is not None:
        board.oracle_passes.append(snapshot.oracle.passed)
    board.round_progress.append(
        RoundProgress(
            oracle_passed=snapshot.oracle.passed if snapshot.oracle else 0,
            suite_passed=snapshot.passed_tests,
            collection_errors=snapshot.collection_errors,
            remaining_removed=board.remaining_removed,
        )
    )
    emit_test_run(snapshot, raw)
    return snapshot


def format_test_failures_as_directives(snapshot: TestRunSnapshot) -> str:
    """The failures to fix, oracle first; the output tail reaches the fixer once, in `last_test`."""
    if snapshot.passed:
        return ""
    parts: list[str] = []
    oracle = snapshot.oracle
    if oracle is not None and oracle.failed:
        parts.append(
            f"Oracle: {oracle.passed} of {oracle.passed + oracle.failed} passed; failing: {', '.join(oracle.failing_ids)}"
        )
        parts.extend(
            f"  {failure['test_id']}: {_one_line(failure)}"
            for failure in _distinct_failures(oracle.failures, message_chars=300)
        )
    if snapshot.failure_kind == "collection" and snapshot.collection_errors:
        failed_step = "The build failed with" if snapshot.build_tool == "maven" else "pytest collection failed with"
        parts.append(f"{failed_step} {snapshot.collection_errors} error(s); 0 tests executed.")
    if snapshot.stopped_early:
        parts.append(f"{snapshot.stopped_early}.")
    for failure in _distinct_failures(snapshot.failures, message_chars=500):
        line = _one_line(failure)
        if failure["tests"] > 1:
            line += f" [{failure['tests']} tests]"
        parts.append(line)
    for failure in snapshot.failures:
        if failure.suggested_fix or failure.files_to_inspect:
            hint = f"{failure.test_id}:"
            if failure.suggested_fix:
                hint += f" suggested_fix: {failure.suggested_fix}"
            if failure.files_to_inspect:
                hint += f" files_to_inspect: {', '.join(failure.files_to_inspect)}"
            parts.append(hint)
    if not parts and snapshot.failed_tests:
        parts.append(f"{snapshot.failed_tests} test(s) failed.")
    return "\n".join(parts) if parts else "Tests failed; see last_test."


_PYTEST_SECTION_HEADER = re.compile(r"^_{3,} (.+?) _{3,}$", re.MULTILINE)
_PYTEST_ERROR_LINE = re.compile(r"^E\s+(.+)$", re.MULTILINE)
_MAX_PARSED_FAILURES = 20


def _pytest_sections(block: str) -> list[tuple[str, str]]:
    """``(title, body)`` for each ``____ title ____`` section of a pytest FAILURES/ERRORS block."""
    parts = _PYTEST_SECTION_HEADER.split(block.split("= short test summary info =")[0])
    return [(parts[i].strip(), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]


_PYTEST_LOCATION_LINE = re.compile(r"^(\S+\.py):(\d+):", re.MULTILINE)


def _failure_from_section(test_id: str | None, body: str, *, default_type: str) -> TestFailure:
    """Error type and message come from the first ``E   `` line pytest prints for the failure;
    the location from the last ``path.py:line:`` line, the frame that raised."""
    error_type, error_message = default_type, body[:500]
    locations = [location for location in _PYTEST_LOCATION_LINE.findall(body) if not is_library_frame(location[0])]
    file_path, line_number = (locations[-1][0], int(locations[-1][1])) if locations else (None, None)
    match = _PYTEST_ERROR_LINE.search(body)
    if match:
        line = match.group(1).strip()
        head, separator, rest = line.partition(":")
        if separator and re.fullmatch(r"[\w.]+", head):
            error_type, error_message = head.rsplit(".", 1)[-1], rest.strip()[:500]
        else:
            error_message = line[:500]
    return TestFailure(
        test_id=test_id,
        error_type=error_type,
        error_message=error_message,
        traceback=body,
        file_path=file_path,
        line_number=line_number,
    )


def parse_test_failures_from_raw(raw_output: str) -> list[TestFailure]:
    # Truncated output can lose the FAILURES header while keeping its sections (pyswarms: the
    # last 2500 of 3596 lines); then every section is read, collection errors left to their parser.
    region = re.split(r"(?:^|\n)=+ FAILURES =+\n", raw_output)[-1]
    failures = [
        _failure_from_section(title, body, default_type="AssertionError")
        for title, body in _pytest_sections(region)
        if not title.startswith("ERROR collecting")
    ]
    return failures[:_MAX_PARSED_FAILURES]


_UNITTEST_SECTION = re.compile(
    # A test with a docstring has its first line between the header and the dashes.
    r"^={20,}\n(?:FAIL|ERROR): \S+ \(([^)\n]+)\)\n(?:[^\n]*\n)??-{20,}\n(.*?)(?=^={20,}\n|^-{20,}\nRan \d+ tests?)",
    re.MULTILINE | re.DOTALL,
)
_UNITTEST_ERROR_LINE = re.compile(r"^([A-Za-z_][\w.]*): (.*)$", re.MULTILINE)
_TRACEBACK_FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+)', re.MULTILINE)


def parse_unittest_failures_from_raw(raw_output: str) -> list[TestFailure]:
    """``FAIL:`` / ``ERROR:`` sections of unittest output.

    The error is the traceback's last ``Type: message`` line (an import error is wrapped in
    unittest's "Failed to import test module" first); the location is the last frame outside
    the interpreter and installed packages, as the container prints it (e.g. ``/work/...``).
    """
    failures = [_traceback_failure(test_id.strip(), body) for test_id, body in _UNITTEST_SECTION.findall(raw_output)]
    return failures[:_MAX_PARSED_FAILURES]


def _traceback_failure(test_id: str | None, body: str) -> TestFailure:
    """The traceback's last ``Type: message`` line, and its last frame outside the interpreter
    and installed packages, as the container prints it (e.g. ``/work/...``)."""
    errors = _UNITTEST_ERROR_LINE.findall(body)
    error_type, error_message = errors[-1] if errors else ("Error", body.strip()[:500])
    frames = [
        (path, int(line))
        for path, line in _TRACEBACK_FRAME.findall(body)
        if not is_library_frame(path)
    ]
    file_path, line_number = frames[-1] if frames else (None, None)
    return TestFailure(
        test_id=test_id,
        error_type=error_type.rsplit(".", 1)[-1],
        error_message=error_message.strip()[:500],
        traceback=body.strip(),
        file_path=file_path,
        line_number=line_number,
    )


def parse_uncaught_traceback_from_raw(raw_output: str) -> list[TestFailure]:
    """A run that died before any test report: unittest's loader raising on an import
    (LedgerHQ/marshmallow_dataclass), or pytest failing to import a conftest
    (nerandell/async_retrial). The last traceback is the failure."""
    start = raw_output.rfind("Traceback (most recent call last):")
    if start >= 0:
        return [_traceback_failure(None, raw_output[start:])]
    # pytest prints a conftest import error in its own format: `path.py:N: in` frames, `E   ` lines.
    conftest = raw_output.rfind("ImportError while loading conftest")
    if conftest >= 0:
        return [_failure_from_section(None, raw_output[conftest:], default_type="ImportError")]
    return []


def parse_collection_failures_from_raw(raw_output: str) -> list[TestFailure]:
    blocks = re.split(r"(?:^|\n)=+ ERRORS =+\n", raw_output)
    if len(blocks) < 2:
        return []
    failures: list[TestFailure] = []
    for title, body in _pytest_sections(blocks[-1]):
        match = re.search(r"ERROR collecting\s+(\S+)", title, flags=re.IGNORECASE)
        if match:
            failures.append(_failure_from_section(match.group(1), body, default_type="CollectionError"))
    return failures[:_MAX_PARSED_FAILURES]
