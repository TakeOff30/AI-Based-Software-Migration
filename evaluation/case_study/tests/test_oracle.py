"""The oracle counts only when it collected exactly its node ids; regressions are judged by node id."""

from pathlib import Path

from evaluation.case_study.oracle import (
    ReferenceTests,
    files_referencing,
    read_junit,
    regressions,
    score_oracle,
    stage_support,
)
from evaluation.case_study.subject import Subject

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest">
  <testcase classname="tests.clients.test_lm" name="test_call" />
  <testcase classname="tests.clients.test_lm.TestLM" name="test_stream[True]"><failure message="x" /></testcase>
  <testcase classname="tests.clients.test_lm.TestLM" name="test_stream[True]"><error message="teardown" /></testcase>
  <testcase classname="tests.utils.test_misc" name="test_skip"><skipped message="s" /></testcase>
  <testcase classname="" name="tests.adapters.test_json"><error message="collection failure" /></testcase>
  <testcase classname="" name="tests.unit.test_optional"><skipped message="module-level skip" /></testcase>
</testsuite></testsuites>
"""
FILES = ["tests/clients/test_lm.py", "tests/utils/test_misc.py", "tests/adapters/test_json.py"]


def test_junit_gives_node_ids_with_classes_params_and_the_worst_outcome(tmp_path: Path):
    path = tmp_path / "suite.xml"
    path.write_text(JUNIT, encoding="utf-8")

    result = read_junit(path, FILES)

    assert result.outcomes == {
        "tests/clients/test_lm.py::test_call": "passed",
        "tests/clients/test_lm.py::TestLM::test_stream[True]": "error",
        "tests/utils/test_misc.py::test_skip": "skipped",
    }
    assert result.collection_errors == ["tests.adapters.test_json"]
    assert read_junit(tmp_path / "missing.xml", FILES) is None


def _outcomes(**outcomes: str):
    from evaluation.case_study.oracle import TestOutcomes

    return TestOutcomes(outcomes={k.replace("__", "::"): v for k, v in outcomes.items()})


def test_the_oracle_passes_only_with_exactly_its_node_ids_all_passing():
    expected = ["test_o.py::test_a", "test_o.py::test_b"]

    assert score_oracle(_outcomes(**{"test_o.py__test_a": "passed", "test_o.py__test_b": "passed"}), expected).all_passed
    padded = score_oracle(_outcomes(**{"test_o.py__test_a": "passed", "test_o.py__test_b": "passed",
                                       "test_o.py__test_pad": "passed"}), expected)
    assert not padded.all_passed and padded.unexpected == ["test_o.py::test_pad"]
    missing = score_oracle(_outcomes(**{"test_o.py__test_a": "passed"}), expected)
    assert (missing.passed, missing.missing, missing.not_passed) == (1, ["test_o.py::test_b"], ["test_o.py::test_b"])
    assert not score_oracle(None, expected).all_passed
    assert not score_oracle(_outcomes(), []).all_passed


def test_regressions_ignore_tests_that_touched_the_outgoing_library():
    reference = ReferenceTests(
        subject_id="s", inputs_sha256="k", source_touching_files=["tests/test_lm.py"],
        passed=["tests/test_lm.py::test_mocked_litellm", "tests/test_utils.py::test_parse", "tests/test_utils.py::test_gone"],
    )
    final = _outcomes(**{"tests/test_lm.py__test_mocked_litellm": "failed", "tests/test_utils.py__test_parse": "passed"})

    assert regressions(reference, final) == ["tests/test_utils.py::test_gone"]
    assert regressions(None, final) is None and regressions(reference, None) is None


def test_files_referencing_finds_imports_and_patch_strings(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("import litellm\n", encoding="utf-8")
    (tmp_path / "tests" / "test_b.py").write_text('mock.patch("litellm.completion")\n', encoding="utf-8")
    (tmp_path / "tests" / "test_c.py").write_text("my_litellm_like = 1\n", encoding="utf-8")

    assert files_referencing(tmp_path, ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"], ["litellm"]) == [
        "tests/test_a.py", "tests/test_b.py"]


def test_the_oracle_is_staged_into_the_build_context_with_its_guard(tmp_path: Path):
    subjects = Path(__file__).resolve().parents[1] / "subjects"
    subject = Subject.load(subjects / "dspy.toml")

    staged = stage_support(subject, tmp_path)

    assert {p.name for p in staged.iterdir()} >= {"oracle", "run_oracle.sh", "run_tests.sh", "offline_env.sh"}
    oracle = staged / "oracle"
    assert {"conftest.py", "pytest.ini", "node_ids.txt", "case_study_oracle_guard.py", "guard.json"} <= {
        p.name for p in oracle.iterdir()}
    assert '"any-llm-sdk"' in (oracle / "guard.json").read_text(encoding="utf-8")
