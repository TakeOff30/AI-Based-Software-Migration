import os

import pytest

from models import Blackboard, MigrationOutcome
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import (
    BudgetExceeded,
    BudgetLimits,
    BudgetTracker,
    build_budget_abort_outcome,
    format_budget_log_block,
    load_budget_limits,
)


def test_load_budget_limits_defaults():
    limits = load_budget_limits(overrides=None)
    assert limits.llm_calls_limit == 100
    assert limits.fixer_iterations_limit == 5


def test_load_budget_limits_env_override(monkeypatch):
    monkeypatch.setenv("MAX_LLM_CALLS", "42")
    monkeypatch.setenv("MAX_FIXER_ITERATIONS", "3")
    limits = load_budget_limits(overrides=None)
    assert limits.llm_calls_limit == 42
    assert limits.fixer_iterations_limit == 3


def test_record_llm_calls_up_to_limit():
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=3, fixer_iterations_limit=5))
    tracker.record_llm_call()
    tracker.record_llm_call()
    tracker.record_llm_call()
    assert board.llm_calls == 3
    with pytest.raises(BudgetExceeded) as exc:
        tracker.record_llm_call()
    assert exc.value.kind == "llm_calls"


def test_begin_fixer_iteration_up_to_limit():
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=100, fixer_iterations_limit=2))
    tracker.begin_fixer_iteration()
    tracker.begin_fixer_iteration()
    assert board.fixer_iterations == 2
    with pytest.raises(BudgetExceeded) as exc:
        tracker.begin_fixer_iteration()
    assert exc.value.kind == "fixer_iterations"


def test_build_budget_abort_outcome():
    board = Blackboard(spec=minimal_migration_spec(), llm_calls=100, fixer_iterations=2, wave=1)
    outcome = build_budget_abort_outcome(
        board,
        kind="llm_calls",
        limits=BudgetLimits(),
    )
    assert outcome.status == "abort"
    assert outcome.tests_passed is False
    assert outcome.budget_exceeded == "llm_calls"
    assert "100" in (outcome.abort_reason or "")


def test_format_budget_log_block_contains_counters():
    board = Blackboard(spec=minimal_migration_spec(), llm_calls=7, fixer_iterations=1)
    text = format_budget_log_block(board, BudgetLimits())
    assert "llm_calls=7" in text
    assert "fixer_iterations=1" in text
