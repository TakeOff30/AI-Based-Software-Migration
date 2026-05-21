from graph.utils import (
    build_test_run_snapshot,
    format_test_failures_as_directives,
)


def test_build_test_run_snapshot_passing_pytest_output():
    result = {
        "status": "success",
        "passed": True,
        "raw_output": "===== 3 passed in 1.2s =====",
        "timed_out": False,
    }
    snap = build_test_run_snapshot(result)
    assert snap.passed is True
    assert snap.status == "success"


def test_format_test_failures_as_directives_includes_tail():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": "FAILED test_foo.py::test_bar - AssertionError: x",
            "timed_out": False,
        }
    )
    text = format_test_failures_as_directives(snap)
    assert "FAILED" in text or "failed" in text.lower()
