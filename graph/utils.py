"""Graph helpers: deterministic apply/test for the orchestrator (no LLM)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from models import Blackboard, ExecutionReport, PatchResult, ProposedPatch
from models.testing import TestFailure, TestRunSnapshot
from models.input_layer import MigrationSpec
from tools import diff_tools, execution, write_tools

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
    """Apply ``board.proposed`` after patch review approval (or when ``allow_revise``)."""
    if board.proposed is None:
        return ExecutionReport(results=[], iteration=board.wave)
    if not allow_revise and (
        board.last_review is None or board.last_review.batch_decision != "approve"
    ):
        raise ValueError("Cannot apply patches before patch-reviewer approval.")

    spec = board.spec
    source_root = spec.source_repo_path.resolve()
    target_root = spec.target_repo_path.resolve()
    results = [
        _apply_patch(patch, spec=spec, source_root=source_root, target_root=target_root)
        for patch in board.proposed.patches
    ]
    report = ExecutionReport(results=results, iteration=board.proposed.wave_id)
    board.last_apply = report
    return report


def patches_already_applied_for_wave(board: Blackboard) -> bool:
    if board.proposed is None or board.last_apply is None:
        return False
    if board.last_apply.iteration != board.proposed.wave_id:
        return False
    if not board.last_apply.results:
        return False
    return all(r.status == "applied" for r in board.last_apply.results)


def apply_and_test_proposed_batch(board: Blackboard) -> dict[str, Any]:
    """
    Apply the current proposed batch (without patch-review approval) and run migration tests.

    Skips apply when the batch is empty or already applied for the current wave_id.
    """
    if board.proposed is None or not board.proposed.patches:
        return {
            "applied": 0,
            "failed": 0,
            "skipped": True,
            "errors": [],
            "tests": None,
            "tests_passed": None,
        }

    apply_payload: dict[str, Any] = {"applied": 0, "failed": 0, "skipped": 0, "errors": []}
    if not patches_already_applied_for_wave(board):
        try:
            report = apply_proposed_batch(board, allow_revise=True)
        except ValueError as exc:
            return {
                "applied": 0,
                "failed": 0,
                "skipped": False,
                "errors": [],
                "error": str(exc),
                "tests": None,
                "tests_passed": False,
            }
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
            board.fixer_directives = "\n".join(lines) if lines else "Patch apply failed."
        apply_payload = {
            "applied": sum(1 for r in report.results if r.status == "applied"),
            "failed": failed,
            "skipped": sum(1 for r in report.results if r.status == "skipped"),
            "errors": errors,
        }

    snapshot = run_migration_tests(board)
    if not snapshot.passed:
        board.fixer_directives = format_test_failures_as_directives(snapshot)
    tests_response = build_test_run_tool_response(snapshot)
    return {
        **apply_payload,
        "tests": tests_response,
        "tests_passed": snapshot.passed,
    }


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


_MAVEN_SUREFIRE_RE = re.compile(
    r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)"
    r"(?:,\s*Skipped:\s*(\d+))?",
    flags=re.IGNORECASE,
)


def _is_maven_test_output(tail: str) -> bool:
    return bool(
        re.search(
            r"\[INFO\]\s+BUILD|\[ERROR\]\s+Failed to execute goal.*maven|Tests run:",
            tail,
            flags=re.IGNORECASE,
        )
    )


def _maven_build_has_test_failures(tail: str) -> bool:
    if not re.search(r"\[INFO\]\s+BUILD FAILURE", tail, flags=re.IGNORECASE):
        return False
    return bool(
        re.search(
            r"There are test failures|maven-surefire-plugin.*MojoFailure",
            tail,
            flags=re.IGNORECASE,
        )
    )


def _infer_maven_test_counts(tail: str) -> tuple[int, int, int] | None:
    matches = _MAVEN_SUREFIRE_RE.findall(tail)
    if not matches:
        return None
    total = passed_n = failed_n = 0
    for run_s, fail_s, err_s, skip_s in matches:
        run = int(run_s)
        failures = int(fail_s)
        errors = int(err_s)
        skipped = int(skip_s or 0)
        total += run
        module_failed = failures + errors
        failed_n += module_failed
        passed_n += max(0, run - module_failed - skipped)
    if _maven_build_has_test_failures(tail) and failed_n == 0:
        failed_n = 1
    return (total, passed_n, failed_n)


def _infer_unittest_test_counts(tail: str) -> tuple[int, int, int] | None:
    ran = re.search(r"Ran\s+(\d+)\s+tests?", tail, flags=re.IGNORECASE)
    if not ran:
        return None
    total = int(ran.group(1))
    summary = tail[-800:]
    if re.search(r"\bOK\b", summary, flags=re.MULTILINE):
        return (total, total, 0)
    failed = re.search(
        r"FAILED\s*\(\s*(?:failures=(\d+))?(?:,\s*)?(?:errors=(\d+))?\s*\)",
        summary,
        flags=re.IGNORECASE,
    )
    if failed:
        failures = int(failed.group(1) or 0)
        errors = int(failed.group(2) or 0)
        failed_n = failures + errors or total
        return (total, max(0, total - failed_n), failed_n)
    return None


def _infer_pytest_test_counts(tail: str) -> tuple[int, int, int] | None:
    pytest_matches = re.findall(
        r"(\d+)\s+passed(?:,\s*(\d+)\s+failed)?(?:\s+in\b|\s*$)",
        tail,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    if pytest_matches:
        p_s, f_s = pytest_matches[-1]
        passed_n, failed_n = int(p_s), int(f_s or 0)
        return (passed_n + failed_n, passed_n, failed_n)
    failed_only = re.search(
        r"(\d+)\s+failed(?:,\s*(\d+)\s+passed)?(?:\s+in\b|\s*$)",
        tail,
        flags=re.IGNORECASE,
    )
    if failed_only:
        failed_n = int(failed_only.group(1))
        passed_n = int(failed_only.group(2) or 0)
        return (passed_n + failed_n, passed_n, failed_n)
    return None


def _infer_test_counts(raw_output: str) -> tuple[int, int, int]:
    if not raw_output.strip():
        return (0, 0, 0)
    tail = raw_output[-16000:]
    if _is_maven_test_output(tail):
        maven_counts = _infer_maven_test_counts(tail)
        if maven_counts is not None:
            return maven_counts
        if _maven_build_has_test_failures(tail):
            return (0, 0, 1)
    unittest_counts = _infer_unittest_test_counts(tail)
    if unittest_counts is not None:
        return unittest_counts
    pytest_counts = _infer_pytest_test_counts(tail)
    if pytest_counts is not None:
        return pytest_counts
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
        if snapshot.total_tests:
            return f"{snapshot.failed_tests} of {snapshot.total_tests} test(s) failed."
        if _maven_build_has_test_failures(snapshot.raw_output_tail):
            return "Maven build failed with test failures (counts not in log tail)."
        return "Tests did not pass (failure count unknown; see output_tail)."
    if snapshot.total_tests == 0:
        if _maven_build_has_test_failures(snapshot.raw_output_tail):
            return "Maven build failed with test failures (counts not in log tail)."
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
