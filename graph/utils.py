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


def _report_raw_tail(raw_output: str, max_lines: int = _REPORT_RAW_MAX_LINES) -> str:
    lines = raw_output.splitlines()
    if len(lines) <= max_lines:
        return raw_output
    return "\n".join(lines[-max_lines:])


def _is_test_file(path: Path) -> bool:
    return path.name.startswith("test_") or path.name.endswith("_test.py")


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

    if _is_test_file(resolved_path):
        return PatchResult(
            file_path=effective_file_path,
            status="skipped",
            error="Skipped test file patch.",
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


def apply_proposed_batch(board: Blackboard) -> ExecutionReport:
    """Apply ``board.proposed`` after patch review approval."""
    if board.proposed is None:
        return ExecutionReport(results=[], iteration=board.wave)
    if board.last_review is None or board.last_review.batch_decision != "approve":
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


def _infer_test_counts(raw_output: str) -> tuple[int, int, int]:
    if not raw_output.strip():
        return (0, 0, 0)
    tail = raw_output[-16000:]
    pytest_matches = re.findall(r"(\d+)\s+passed(?:,\s*(\d+)\s+failed)?", tail, flags=re.IGNORECASE)
    if pytest_matches:
        p_s, f_s = pytest_matches[-1]
        passed_n, failed_n = int(p_s), int(f_s or 0)
        return (passed_n + failed_n, passed_n, failed_n)
    m = re.search(r"Ran\s+(\d+)\s+tests?", tail, flags=re.IGNORECASE)
    if m and re.search(r"\bOK\b", tail[-800:], flags=re.MULTILINE):
        n = int(m.group(1))
        return (n, n, 0)
    return (0, 0, 0)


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
