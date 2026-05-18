"""``migration_plan_iteration`` formula used after formatter coercion."""

import pytest

from tests.conftest import retry_validation_report
from utils.agent_utils import migration_plan_iteration


def test_iteration_first_attempt_is_one() -> None:
    assert migration_plan_iteration(None) == 1


@pytest.mark.parametrize(
    ("validator_iteration", "expected_plan_iteration"),
    [(0, 2), (1, 3), (2, 4)],
)
def test_iteration_after_validation(
    validator_iteration: int, expected_plan_iteration: int
) -> None:
    vr = retry_validation_report(
        iteration=validator_iteration,
        retry_reason="r",
        raw_output="out",
    )
    assert migration_plan_iteration(vr) == expected_plan_iteration
