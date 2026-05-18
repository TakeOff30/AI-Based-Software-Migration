"""Repair layer for inconsistent LLM ``ValidationReport`` payloads."""

from models import ValidationReport


def test_retry_without_retry_reason_derives_from_first_failure() -> None:
    r = ValidationReport.model_validate(
        {
            "all_passed": False,
            "failures": [
                {
                    "error_type": "AttributeError",
                    "error_message": "broken",
                    "traceback": "tb",
                    "suggested_fix": None,
                    "files_to_inspect": [],
                }
            ],
            "total_tests": 1,
            "passed_tests": 0,
            "failed_tests": 1,
            "next_action": "retry",
            "iteration": 0,
            "raw_output": "out",
        }
    )
    assert r.retry_reason is not None
    assert "AttributeError" in r.retry_reason
    assert "broken" in r.retry_reason


def test_abort_without_abort_reason_backfilled() -> None:
    r = ValidationReport.model_validate(
        {
            "all_passed": False,
            "failures": [],
            "total_tests": 0,
            "passed_tests": 0,
            "failed_tests": 0,
            "next_action": "abort",
            "iteration": 0,
            "raw_output": "",
        }
    )
    assert r.abort_reason is not None


def test_success_leaves_reasons_optional() -> None:
    r = ValidationReport.model_validate(
        {
            "all_passed": True,
            "failures": [],
            "total_tests": 1,
            "passed_tests": 1,
            "failed_tests": 0,
            "next_action": "success",
            "iteration": 0,
            "raw_output": "OK",
            "retry_reason": None,
            "abort_reason": None,
        }
    )
    assert r.retry_reason is None
    assert r.abort_reason is None
