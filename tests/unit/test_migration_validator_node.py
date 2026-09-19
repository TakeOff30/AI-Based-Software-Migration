"""Deterministic success short-circuit in validate_migration_node."""

from pathlib import Path
from unittest.mock import sentinel

import pytest

from graph import migration_validator_node as mvn
from models import MigrationPlan, MigrationSpec, SBOMDiff, ValidationReport
from models.migration_validator.test_failure import TestFailure as FailureRow
from models.pipeline_state import PipelineState


def _minimal_spec(*, max_retries: int = 5) -> MigrationSpec:
    return MigrationSpec(
        migration_type="version",
        sbom_diff=SBOMDiff(),
        source_repo_path=Path("/tmp/src-unused"),
        target_repo_path=Path("/tmp/tgt-unused"),
        test_command="pytest",
        python_version="3.12",
        max_retries=max_retries,
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("noise\n===== 5 passed in 1.2s ======", (5, 5, 0)),
        ("3 passed, 2 failed in 1s — retry branch unused here", (5, 3, 2)),
        ("", (0, 0, 0)),
    ],
)
def test_infer_test_counts_pytest(raw: str, expected: tuple[int, int, int]) -> None:
    assert mvn._infer_test_counts(raw) == expected


def test_infer_test_counts_unittest_ok() -> None:
    raw = "Ran 4 tests in 0.01s\n\nOK\n"
    assert mvn._infer_test_counts(raw) == (4, 4, 0)


def test_success_branch_skips_structured_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_coerce(*_a: object, **_k: object) -> object:
        raise AssertionError("coerce_structured_output must not run when tests pass")

    monkeypatch.setattr(mvn, "coerce_structured_output", fail_coerce)
    monkeypatch.setattr(
        mvn.execution,
        "run_tests",
        lambda *a, **k: {
            "status": "success",
            "passed": True,
            "exit_code": 0,
            "timed_out": False,
            "raw_output": "==== 2 passed in 0.5s ====\n",
        },
    )

    state = PipelineState(migration_spec=_minimal_spec())
    out = mvn.validate_migration_node(state)

    report = out["validation_report"]
    assert report.all_passed is True
    assert report.next_action == "success"
    assert report.failures == []
    assert report.total_tests == 2
    assert report.passed_tests == 2
    assert report.failed_tests == 0
    assert "initial_test_output" in out
    assert out["validation_iteration"] == 1


def test_failure_branch_still_calls_coerce(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_report = sentinel.fake_validation_report

    def fake_coerce(*_a: object, **_k: object) -> object:
        return fake_report

    monkeypatch.setattr(mvn, "coerce_structured_output", fake_coerce)
    monkeypatch.setattr(
        mvn.execution,
        "run_tests",
        lambda *a, **k: {
            "status": "success",
            "passed": False,
            "exit_code": 1,
            "timed_out": False,
            "raw_output": "FAILED\n",
        },
    )

    state = PipelineState(migration_spec=_minimal_spec())
    out = mvn.validate_migration_node(state)
    assert out["validation_report"] is fake_report
    assert out["validation_iteration"] == 1


def test_deterministic_abort_when_validation_pass_equals_max_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retry_report = ValidationReport(
        all_passed=False,
        failures=[
            FailureRow(
                error_type="AssertionError",
                error_message="x",
                traceback="",
                suggested_fix=None,
                files_to_inspect=[],
            )
        ],
        total_tests=1,
        passed_tests=0,
        failed_tests=1,
        next_action="retry",
        iteration=4,
        retry_reason="still bad",
        raw_output="BAD",
    )

    monkeypatch.setattr(mvn, "coerce_structured_output", lambda **_k: retry_report)
    monkeypatch.setattr(
        mvn.execution,
        "run_tests",
        lambda *a, **k: {
            "status": "success",
            "passed": False,
            "exit_code": 1,
            "timed_out": False,
            "raw_output": "FAILED\n",
        },
    )

    spec = _minimal_spec(max_retries=5)
    state = PipelineState(migration_spec=spec, validation_iteration=4)
    out = mvn.validate_migration_node(state)

    assert out["validation_iteration"] == 5
    final = out["validation_report"]
    assert final.next_action == "abort"
    assert final.abort_reason is not None


def test_retry_preserved_below_iteration_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    retry_report = ValidationReport(
        all_passed=False,
        failures=[
            FailureRow(
                error_type="AssertionError",
                error_message="x",
                traceback="",
                suggested_fix=None,
                files_to_inspect=[],
            )
        ],
        total_tests=1,
        passed_tests=0,
        failed_tests=1,
        next_action="retry",
        iteration=3,
        retry_reason="keep going",
        raw_output="BAD",
    )

    monkeypatch.setattr(mvn, "coerce_structured_output", lambda **_k: retry_report)
    monkeypatch.setattr(
        mvn.execution,
        "run_tests",
        lambda *a, **k: {
            "status": "success",
            "passed": False,
            "exit_code": 1,
            "timed_out": False,
            "raw_output": "FAILED\n",
        },
    )

    state = PipelineState(migration_spec=_minimal_spec(max_retries=5), validation_iteration=3)
    out = mvn.validate_migration_node(state)
    assert out["validation_iteration"] == 4
    assert out["validation_report"].next_action == "retry"


# --- an empty plan on the first validation earns one retry with the failures ---

def _abort_report(iteration: int, error_type: str = "AttributeError") -> ValidationReport:
    return ValidationReport(
        all_passed=False,
        failures=[
            FailureRow(
                error_type=error_type,
                error_message="boom",
                traceback="pkg/mod.py:3",
                file_path="pkg/mod.py",
                suggested_fix=None,
                files_to_inspect=["pkg/mod.py"],
            )
        ],
        total_tests=1,
        passed_tests=0,
        failed_tests=1,
        next_action="abort",
        iteration=iteration,
        abort_reason="Convergence stall: migration_plan.patches is empty",
        raw_output="raw",
    )


def _state_with_empty_plan(previous: ValidationReport | None) -> PipelineState:
    return PipelineState(
        migration_spec=_minimal_spec(),
        migration_plan=MigrationPlan(patches=[], iteration=1, api_mappings={}),
        validation_report=previous,
    )


def test_empty_plan_on_first_validation_is_retried_with_directives() -> None:
    report = mvn._retry_first_empty_plan(_abort_report(iteration=0), _state_with_empty_plan(None))

    assert report.next_action == "retry"
    assert report.abort_reason is None
    assert report.retry_reason
    assert "pkg/mod.py" in (report.migrator_directives or "")


def test_empty_plan_after_a_retry_still_aborts() -> None:
    previous = _abort_report(iteration=0).model_copy(update={"next_action": "retry", "abort_reason": None, "retry_reason": "r"})
    report = mvn._retry_first_empty_plan(_abort_report(iteration=1), _state_with_empty_plan(previous))

    assert report.next_action == "abort"


def test_infrastructure_abort_is_never_retried() -> None:
    report = mvn._retry_first_empty_plan(
        _abort_report(iteration=0, error_type="InfrastructureError"), _state_with_empty_plan(None)
    )

    assert report.next_action == "abort"
