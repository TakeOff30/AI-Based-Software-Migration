"""Deterministic success short-circuit in validate_migration_node."""

from pathlib import Path
from unittest.mock import sentinel

import pytest

from graph import migration_validator_node as mvn
from models import MigrationSpec, SBOMDiff, ValidationReport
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
