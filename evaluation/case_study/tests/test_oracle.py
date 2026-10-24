"""The oracle counts only when it collected exactly its node ids; regressions are judged by node id."""

from pathlib import Path

from evaluation.case_study.oracle import (
    ReferenceTests,
    read_junit,
    regressions,
    score_oracle,
    test_files as list_test_files,
)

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


def test_regressions_ignore_tests_that_touched_the_outgoing_library_but_not_their_neighbours():
    reference = ReferenceTests(
        subject_id="s", inputs_sha256="k", source_touching_files=["tests/test_lm.py"],
        source_touching_tests=["tests/test_lm.py::test_mocked_litellm"],
        passed=["tests/test_lm.py::test_mocked_litellm", "tests/test_lm.py::test_trailing_comma",
                "tests/test_utils.py::test_parse", "tests/test_utils.py::test_gone"],
    )
    final = _outcomes(**{"tests/test_lm.py__test_mocked_litellm": "failed", "tests/test_utils.py__test_parse": "passed"})

    assert regressions(reference, final) == ["tests/test_lm.py::test_trailing_comma", "tests/test_utils.py::test_gone"]
    assert regressions(None, final) is None and regressions(reference, None) is None


SUREFIRE = """<?xml version="1.0" encoding="UTF-8"?>
<testsuites>
<testsuite name="org.apache.ds.common.JSONUtilsTest" tests="2">
  <testcase name="testToJson" classname="org.apache.ds.common.JSONUtilsTest" time="0.1"/>
  <testcase name="testParse" classname="org.apache.ds.common.JSONUtilsTest" time="0.1"><failure message="x"/></testcase>
</testsuite>
<testsuite name="org.apache.ds.api.ServiceTest$Nested" tests="1">
  <testcase name="testList" classname="org.apache.ds.api.ServiceTest$Nested" time="0.1"><skipped/></testcase>
</testsuite>
</testsuites>
"""
JAVA_FILES = ["common/src/test/java/org/apache/ds/common/JSONUtilsTest.java",
              "api/src/test/java/org/apache/ds/api/ServiceTest.java"]


def test_surefire_reports_give_node_ids_on_the_test_files_of_each_module(tmp_path: Path):
    path = tmp_path / "suite.xml"
    path.write_text(SUREFIRE, encoding="utf-8")

    assert read_junit(path, JAVA_FILES).outcomes == {
        "common/src/test/java/org/apache/ds/common/JSONUtilsTest.java::testToJson": "passed",
        "common/src/test/java/org/apache/ds/common/JSONUtilsTest.java::testParse": "failed",
        "api/src/test/java/org/apache/ds/api/ServiceTest.java::Nested::testList": "skipped",
    }


def test_java_test_files_are_listed_for_a_maven_subject(tmp_path: Path):
    for rel in [*JAVA_FILES, "common/src/main/java/org/apache/ds/common/JSONUtils.java",
                "common/target/test-classes/org/apache/ds/common/CopiedTest.java"]:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("class X {}\n", encoding="utf-8")

    assert list_test_files(tmp_path, "maven") == sorted(JAVA_FILES)
