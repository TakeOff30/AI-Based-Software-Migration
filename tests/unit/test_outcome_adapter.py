from evaluation.timemachine_runner import _apply_outcome_to_result
from models import MigrationOutcome


def test_apply_outcome_success_sets_passed_and_budget_fields():
    result: dict = {"migration_succeeded": False, "passed": False}
    outcome = MigrationOutcome(
        status="success",
        tests_passed=True,
        wave=2,
        reviewer_rounds=1,
        fixer_iterations=1,
        llm_calls=42,
    )
    _apply_outcome_to_result(result, outcome)
    assert result["migration_succeeded"] is True
    assert result["passed"] is True
    assert result["pipeline_llm_calls"] == 42
    assert result["pipeline_budget_exceeded"] is None


def test_apply_outcome_abort_sets_status_and_reason():
    result: dict = {}
    outcome = MigrationOutcome(
        status="abort",
        tests_passed=False,
        abort_reason="Tests still failing after apply.",
        wave=1,
        reviewer_rounds=0,
        fixer_iterations=2,
        llm_calls=10,
        budget_exceeded="fixer_iterations",
    )
    _apply_outcome_to_result(result, outcome)
    assert result["migration_succeeded"] is False
    assert result["passed"] is False
    assert result["pipeline_status"] == "abort"
    assert result["pipeline_budget_exceeded"] == "fixer_iterations"


def test_to_legacy_validation_report_success():
    outcome = MigrationOutcome(
        status="success",
        tests_passed=True,
        wave=1,
        reviewer_rounds=0,
        fixer_iterations=1,
        llm_calls=1,
        test_summary="ok",
    )
    report = outcome.to_legacy_validation_report()
    assert report.next_action == "success"
    assert report.all_passed is True
