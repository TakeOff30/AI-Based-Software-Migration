import re
from typing import Any

from models import ValidationReport
from models.pipeline_state import PipelineState
from system_prompts import migration_validator_system_prompt
from tools import execution
from utils import log_structured_output
from utils.chat_models import make_chat_model

from .structured_output import coerce_structured_output

# Enough tail context for tracebacks; bounded for LLM input.
_VALIDATOR_TEST_OUTPUT_TAIL_LINES = 2500
_REPORT_RAW_MAX_LINES = 150


def _enforce_max_validation_iterations(
    report: ValidationReport,
    *,
    max_iterations: int,
    pass_index: int,
) -> ValidationReport:
    """If the LLM asks to retry past the configured cap, coerce to abort deterministically."""
    if getattr(report, "next_action", None) != "retry":
        return report
    if pass_index < max_iterations:
        return report
    return report.model_copy(
        update={
            "next_action": "abort",
            "abort_reason": (
                f"Maximum validation iterations ({max_iterations}) reached "
                "(configure migration.max_retries in pipeline.toml); tests still failing."
            ),
            "retry_reason": None,
            "migrator_directives": None,
        }
    )


def _retry_first_empty_plan(report: ValidationReport, state: PipelineState) -> ValidationReport:
    """An empty plan on the *first* validation is not a stall yet: retry once with the failures.

    The migrator has only seen the manifest and the baseline output at that point.
    Handing it the parsed failures (files, tracebacks, suggested fixes) is the cheapest
    next step; a second empty plan is a genuine stall and aborts as before.
    """
    if getattr(report, "next_action", None) != "abort" or state.validation_report is not None:
        return report
    if state.migration_plan is not None and state.migration_plan.patches:
        return report
    if any(f.error_type == "InfrastructureError" for f in report.failures):
        return report

    files = []
    for failure in report.failures:
        for path in [failure.file_path, *failure.files_to_inspect]:
            if path and path not in files:
                files.append(path)
    directives = (
        "The first migration pass produced no patches while the suite fails. "
        "Patch the files named by the tracebacks"
        + (f": {', '.join(files)}" if files else "")
        + ". Apply each failure's suggested_fix and call compute_diff per file."
    )
    return report.model_copy(
        update={
            "next_action": "retry",
            "abort_reason": None,
            "retry_reason": "First pass produced no patches; retrying with parsed failures.",
            "migrator_directives": directives,
        }
    )


def _dump(state_value: Any) -> Any:
    if state_value is None:
        return None
    if hasattr(state_value, "model_dump"):
        return state_value.model_dump(mode="json")
    return state_value


#: Held fixed for a study; recorded in `study.json` by the case-study runner.
VALIDATOR_TEMPERATURE = 0.0

_VALIDATOR_MODEL = make_chat_model(temperature=VALIDATOR_TEMPERATURE)


def _report_raw_tail(raw_output: str, max_lines: int = _REPORT_RAW_MAX_LINES) -> str:
    lines = raw_output.splitlines()
    if len(lines) <= max_lines:
        return raw_output
    return "\n".join(lines[-max_lines:])


def _infer_test_counts(raw_output: str) -> tuple[int, int, int]:
    """Best-effort (total_tests, passed_tests, failed_tests) from pytest/unittest summaries."""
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


def _next_iteration(state: PipelineState) -> int:
    prev = state.validation_report
    return 0 if prev is None else prev.iteration + 1


def _deterministic_success_report(state: PipelineState, test_result: dict[str, Any]) -> ValidationReport:
    raw = test_result.get("raw_output") or ""
    total, passed_n, failed_n = _infer_test_counts(raw)
    if total == 0 and passed_n == 0 and failed_n == 0:
        passed_n = total = 1
        failed_n = 0
    return ValidationReport(
        all_passed=True,
        failures=[],
        total_tests=total,
        passed_tests=passed_n,
        failed_tests=failed_n,
        next_action="success",
        iteration=_next_iteration(state),
        raw_output=_report_raw_tail(raw),
        migrator_directives=None,
        retry_reason=None,
        abort_reason=None,
    )


def _tests_green(test_result: dict[str, Any]) -> bool:
    return (
        test_result.get("status") == "success"
        and test_result.get("passed") is True
        and not test_result.get("timed_out")
    )


def validate_migration_node(state: PipelineState) -> dict[str, Any]:
    """Run tests deterministically; on green suite emit ValidationReport without LLM."""
    spec = state.migration_spec
    validation_pass_index = state.validation_iteration + 1

    test_result = execution.run_tests(
        spec.test_command,
        str(spec.target_repo_path),
        timeout_seconds=spec.test_timeout_s,
        truncate_tail_lines=_VALIDATOR_TEST_OUTPUT_TAIL_LINES,
    )

    if isinstance(test_result, dict) and _tests_green(test_result):
        structured = _deterministic_success_report(state, test_result)
        log_structured_output("migration_validator", structured)
        updates: dict[str, Any] = {
            "validation_report": structured,
            "validation_iteration": validation_pass_index,
        }
        if state.validation_report is None:
            raw = test_result.get("raw_output")
            if isinstance(raw, str) and raw.strip():
                updates["initial_test_output"] = raw[:80_000]
        return updates

    findings = {
        "test_run": test_result,
        "migration_spec": _dump(spec),
        "migration_plan": _dump(state.migration_plan),
        "previous_validation_report": _dump(state.validation_report),
    }

    structured = coerce_structured_output(
        model=_VALIDATOR_MODEL,
        schema=ValidationReport,
        system_prompt=migration_validator_system_prompt,
        findings=findings,
        formatter_name="migration_validator",
    )
    structured = _retry_first_empty_plan(structured, state)
    structured = _enforce_max_validation_iterations(
        structured,
        max_iterations=spec.max_retries,
        pass_index=validation_pass_index,
    )
    log_structured_output("migration_validator", structured)

    updates = {
        "validation_report": structured,
        "validation_iteration": validation_pass_index,
    }
    if state.validation_report is None and isinstance(test_result, dict):
        raw = test_result.get("raw_output")
        if isinstance(raw, str) and raw.strip():
            updates["initial_test_output"] = raw[:80_000]

    return updates
