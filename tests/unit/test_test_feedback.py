"""What a test round tells the orchestrator and the fixer: the oracle first and apart, then the suite."""

from pathlib import Path

from graph.test_feedback import ORACLE_SECTION_START, SUITE_SECTION_START, split_test_output
from graph.utils import (
    build_test_run_snapshot,
    build_test_run_tool_response,
    format_test_failures_as_directives,
    summarize_test_snapshot,
)

RUN_TESTS_SH = Path(__file__).resolve().parents[2] / "evaluation" / "case_study" / "oracle_support" / "run_tests.sh"

ORACLE_OUTPUT = """\
=== oracle: /opt/case_study/oracle, its own pytest process ===
.F.E                                                                     [100%]
==================================== ERRORS ====================================
_______________________ ERROR at setup of test_embedder ________________________
/opt/case_study/oracle/conftest.py:40: in guard
    raise RuntimeError("litellm is loaded")
E   RuntimeError: litellm is loaded
=================================== FAILURES ===================================
_____________________________ test_retry_on_429 ______________________________
/opt/case_study/oracle/test_http_oracle.py:88: in test_retry_on_429
    lm("hi")
/app/dspy/clients/lm.py:203: in aforward
    results = await completion(
           ^^^^^^^^^^^^^^^^^^^^^^^
/usr/local/lib/python3.12/urllib/request.py:215: in urlopen
    return opener.open(url, data, timeout)
/opt/venv/lib/python3.12/site-packages/any_llm/api.py:40: in completion
    raise ValueError("bad provider")
E   ValueError: bad provider
=========================== short test summary info ============================
FAILED test_http_oracle.py::test_retry_on_429 - ValueError: bad provider
ERROR test_http_oracle.py::test_embedder - RuntimeError: litellm is loaded
==================== 1 failed, 2 passed, 1 error in 1.10s =====================
"""

SUITE_OUTPUT = """\
=== project test suite ===
....FF
=================================== FAILURES ===================================
__________________________________ test_load ___________________________________
tests/clients/test_lm.py:12: in test_load
    lm = dspy.LM("openai/gpt-4o")
dspy/clients/lm.py:88: in __init__
    from any_llm import Choices
E   ImportError: cannot import name 'Choices' from 'any_llm'
__________________________________ test_two ___________________________________
tests/clients/test_lm.py:20: in test_two
    assert f() == 2
E   assert 1 == 2
=========================== short test summary info ============================
FAILED tests/clients/test_lm.py::test_load - ImportError: cannot import name 'Choices' from 'any_llm'
FAILED tests/clients/test_lm.py::test_two - assert 1 == 2
!!!!!!!!!!!!!!!!!!!!!!!!!! stopping after 2 failures !!!!!!!!!!!!!!!!!!!!!!!!!!!
========================= 2 failed, 4 passed in 3.20s ==========================
"""

ROUND_OUTPUT = "Obtaining file:///app\n  Installing build dependencies: done\n" + ORACLE_OUTPUT + SUITE_OUTPUT


def _failed(raw: str) -> dict:
    return {"status": "success", "passed": False, "raw_output": raw, "timed_out": False}


def test_run_tests_sh_prints_the_markers_the_parser_splits_on():
    script = RUN_TESTS_SH.read_text(encoding="utf-8")

    assert f'echo "{ORACLE_SECTION_START}' in script and f'echo "{SUITE_SECTION_START}"' in script


def test_the_output_splits_into_the_oracle_and_the_suite():
    oracle, suite = split_test_output(ROUND_OUTPUT)

    assert "test_retry_on_429" in oracle and "test_load" not in oracle
    assert "test_load" in suite and "test_retry_on_429" not in suite
    assert split_test_output(SUITE_OUTPUT.split("\n", 1)[1]) == (None, SUITE_OUTPUT.split("\n", 1)[1])


def test_the_oracle_is_counted_apart_from_the_suite():
    snap = build_test_run_snapshot(_failed(ROUND_OUTPUT))

    assert (snap.total_tests, snap.passed_tests, snap.failed_tests) == (6, 4, 2)
    assert snap.oracle is not None
    assert (snap.oracle.passed, snap.oracle.failed) == (2, 2)
    assert snap.oracle.failing_ids == ["test_http_oracle.py::test_retry_on_429", "test_http_oracle.py::test_embedder"]
    assert [f.test_id for f in snap.failures] == ["test_load", "test_two"]


def test_an_early_stop_is_named_in_the_summary():
    snap = build_test_run_snapshot(_failed(ROUND_OUTPUT))

    assert snap.stopped_early == "pytest stopped after 2 failures; the tests after them did not run"
    assert "stopped after 2 failures" in build_test_run_tool_response(snap)["summary"]


def test_a_failure_points_at_the_last_repository_frame_not_the_library():
    snap = build_test_run_snapshot(_failed(ROUND_OUTPUT))
    [retry] = [f for f in snap.oracle.failures if f.test_id == "test_retry_on_429"]

    assert (retry.file_path, retry.line_number) == ("/app/dspy/clients/lm.py", 203)


def test_the_orchestrator_gets_the_oracle_first_and_apart():
    response = build_test_run_tool_response(build_test_run_snapshot(_failed(ROUND_OUTPUT)))

    assert list(response)[:3] == ["status", "passed", "oracle"]
    assert response["oracle"] == {
        "passed": 2,
        "failed": 2,
        "failing_ids": ["test_http_oracle.py::test_retry_on_429", "test_http_oracle.py::test_embedder"],
    }


def test_the_fixer_gets_short_repository_tracebacks_for_the_top_failures():
    summary = summarize_test_snapshot(build_test_run_snapshot(_failed(ROUND_OUTPUT)))

    [first, *_] = summary["oracle"]["failures"]
    assert first["test_id"] == "test_retry_on_429"
    assert "/app/dspy/clients/lm.py:203: in aforward" in first["traceback"]
    assert "results = await completion(" in first["traceback"]
    assert "urllib" not in first["traceback"] and "site-packages" not in first["traceback"]
    assert "^^^" not in first["traceback"]
    assert list(summary)[:3] == ["passed", "failure_kind", "summary"] and list(summary).index("oracle") < list(
        summary
    ).index("failures")


def test_the_tail_is_the_short_summary_not_the_warnings():
    raw = ROUND_OUTPUT.replace(
        "=========================== short test summary info ============================\nFAILED tests/clients",
        "=============================== warnings summary ===============================\n"
        + "dspy/x.py:1: DeprecationWarning: old\n" * 200
        + "=========================== short test summary info ============================\nFAILED tests/clients",
    )
    summary = summarize_test_snapshot(build_test_run_snapshot(_failed(raw)))

    assert "DeprecationWarning" not in summary["output_tail"]
    assert summary["output_tail"].startswith("FAILED tests/clients/test_lm.py::test_load")


def test_directives_list_the_oracle_first_and_carry_no_output_tail():
    text = format_test_failures_as_directives(build_test_run_snapshot(_failed(ROUND_OUTPUT)))

    assert text.index("Oracle") < text.index("cannot import name 'Choices'")
    assert "test_http_oracle.py::test_retry_on_429" in text
    assert "short test summary info" not in text and "Test output tail" not in text


def test_collection_errors_are_counted_over_the_whole_output():
    errors = "".join(
        f"_____ ERROR collecting tests/test_{i}.py _____\nE   ModuleNotFoundError: No module named 'litellm'\n"
        for i in range(30)
    )
    raw = (
        "==================================== ERRORS ====================================\n"
        + errors
        + "x\n" * 20000
        + "========================= 1 passed, 30 errors in 3.20s ==========================\n"
    )

    assert build_test_run_snapshot(_failed(raw)).collection_errors == 30


def test_a_conftest_import_error_is_a_collection_failure():
    raw = (
        "ImportError while loading conftest '/app/tests/conftest.py'.\n"
        "tests/conftest.py:3: in <module>\n    import litellm\n"
        "E   ModuleNotFoundError: No module named 'litellm'\n"
    )
    snap = build_test_run_snapshot(_failed(raw))

    assert snap.failure_kind == "collection"
    assert snap.collection_errors == 1
