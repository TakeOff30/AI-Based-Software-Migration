"""Baseline test run recorded on the blackboard before any patch."""

from graph import baseline_blackboard_node as node_module
from models import Blackboard
from tests.conftest import minimal_migration_spec
from tests.unit.test_pipeline import PYTEST_TEST_FAILURE_OUTPUT


def test_baseline_node_records_parsed_failures_and_leaves_last_test_unset(monkeypatch):
    monkeypatch.setattr(
        node_module.execution,
        "run_tests",
        lambda *a, **k: {
            "status": "success",
            "passed": False,
            "raw_output": PYTEST_TEST_FAILURE_OUTPUT,
            "timed_out": False,
        },
    )
    board = Blackboard(spec=minimal_migration_spec())

    result = node_module.baseline_blackboard_node({"blackboard": board.model_dump(mode="json")})

    updated = Blackboard.model_validate(result["blackboard"])
    assert [f.test_id for f in updated.baseline.failures] == ["test_load", "test_two"]
    assert updated.last_test is None
