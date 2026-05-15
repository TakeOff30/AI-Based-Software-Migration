"""``migration_plan_iteration`` formula used after formatter coercion."""

import pytest

from models import ValidationReport
from models.migration_validator.test_failure import TestFailure as FailureRecord
from utils.migration_plan_iteration import migration_plan_iteration


def test_iteration_first_attempt_is_one() -> None:
    assert migration_plan_iteration(None) == 1


@pytest.mark.parametrize(
    ("validator_iteration", "expected_plan_iteration"),
    [(0, 2), (1, 3), (2, 4)],
)
def test_iteration_after_validation(
    validator_iteration: int, expected_plan_iteration: int
) -> None:
    vr = ValidationReport(
        all_passed=False,
        failures=[
            FailureRecord(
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
        iteration=validator_iteration,
        retry_reason="r",
        raw_output="out",
    )
    assert migration_plan_iteration(vr) == expected_plan_iteration
