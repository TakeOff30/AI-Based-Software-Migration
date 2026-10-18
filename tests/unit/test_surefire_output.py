"""A Maven round's output read into what the agents need: counts, failing tests with project frames, javac errors."""

from graph.surefire_output import compile_errors, failures, is_maven_output, summary_counts

ROUND = """[INFO] Running org.apache.ds.oracle.ProcessTest
21:29:38.736 [main] ERROR org.apache.ds.common.utils.JSONUtils - parse list exception!
com.fasterxml.jackson.databind.JsonMappingException: Unexpected character
\tat com.fasterxml.jackson.databind.JsonMappingException.wrapWithPath(JsonMappingException.java:394)
[ERROR] Tests run: 6, Failures: 1, Errors: 1, Skipped: 0, Time elapsed: 0.46 s <<< FAILURE! - in org.apache.ds.oracle.ProcessTest
[ERROR] importResolvesIds(org.apache.ds.oracle.ProcessTest)  Time elapsed: 0.063 s  <<< FAILURE!
java.lang.AssertionError: expected:<2> but was:<999>
\tat org.junit.Assert.fail(Assert.java:88)
\tat org.junit.Assert.assertEquals(Assert.java:631)
\tat org.apache.ds.oracle.ProcessTest.importResolvesIds(ProcessTest.java:387)
\tat sun.reflect.NativeMethodAccessorImpl.invoke0(Native Method)

[ERROR] exportKeepsTheRest(org.apache.ds.oracle.ProcessTest)  Time elapsed: 0.001 s  <<< ERROR!
java.lang.NullPointerException
\tat org.apache.ds.api.utils.DependentParam.addExportSpecialParam(DependentParam.java:61)
\tat org.apache.ds.api.service.ProcessDefinitionService.addExportTaskNodeSpecialParam(ProcessDefinitionService.java:640)
\tat org.mockito.internal.MockitoCore.mock(MockitoCore.java:65)
\tat org.apache.ds.oracle.ProcessTest.exportKeepsTheRest(ProcessTest.java:227)

[INFO] Results:
[ERROR] Failures:
[ERROR]   ProcessTest.importResolvesIds:387 expected:<2> but was:<999>
[ERROR] Errors:
[ERROR]   ProcessTest.exportKeepsTheRest:61 NullPointer
[ERROR] Tests run: 6, Failures: 1, Errors: 1, Skipped: 0
Tests run: 337, Failures: 1, Errors: 1, Skipped: 1
"""

COMPILE = """[ERROR] COMPILATION ERROR :
[ERROR] /app/dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java:[19,31] package com.alibaba.fastjson does not exist
[ERROR] /app/dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java:[47,12] cannot find symbol
  symbol:   class JSONObject
  location: class org.apache.ds.common.utils.JSONUtils
[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.3:compile (default-compile) on project dolphinscheduler-common: Compilation failure: Compilation failure:
[ERROR] /app/dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java:[19,31] package com.alibaba.fastjson does not exist
Tests run: 0, Failures: 0, Errors: 1, Skipped: 0
"""


def test_the_last_summary_line_gives_the_counts():
    assert summary_counts(ROUND) == (337, 1, 1, 1)
    assert summary_counts(COMPILE) == (0, 0, 1, 0)
    assert summary_counts("1 passed in 0.1s") is None


def test_each_failing_test_comes_with_its_message_and_the_frames_outside_libraries():
    found = failures(ROUND)

    assert [(f.test_id, f.outcome) for f in found] == [
        ("org.apache.ds.oracle.ProcessTest.importResolvesIds", "failed"),
        ("org.apache.ds.oracle.ProcessTest.exportKeepsTheRest", "error"),
    ]
    assert found[0].message == "java.lang.AssertionError: expected:<2> but was:<999>"
    assert found[1].frames == [
        "org.apache.ds.api.utils.DependentParam.addExportSpecialParam(DependentParam.java:61)",
        "org.apache.ds.api.service.ProcessDefinitionService.addExportTaskNodeSpecialParam(ProcessDefinitionService.java:640)",
        "org.apache.ds.oracle.ProcessTest.exportKeepsTheRest(ProcessTest.java:227)",
    ]


def test_javac_errors_are_listed_once_with_paths_in_the_tree_and_their_detail_lines():
    assert compile_errors(COMPILE, workdir="/app") == [
        "dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java:19:31: package com.alibaba.fastjson does not exist",
        "dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java:47:12: cannot find symbol"
        " (symbol:   class JSONObject; location: class org.apache.ds.common.utils.JSONUtils)",
    ]


def test_maven_output_is_told_apart_from_pytest():
    assert is_maven_output(ROUND) and is_maven_output(COMPILE)
    assert not is_maven_output("FAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed, 3 passed in 0.2s\n")


def test_a_compile_failure_becomes_build_failures_located_in_the_tree():
    from graph.surefire_output import test_failures

    found = test_failures(COMPILE, workdir="/app")

    assert [(f.error_type, f.file_path, f.line_number) for f in found] == [
        ("CompilationError", "dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java", 19),
        ("CompilationError", "dolphinscheduler-common/src/main/java/org/apache/ds/common/utils/JSONUtils.java", 47),
    ]
    assert found[0].error_message == "package com.alibaba.fastjson does not exist"


def test_a_failing_test_is_located_at_its_first_project_frame():
    from graph.surefire_output import test_failures

    found = test_failures(ROUND, workdir="/app")

    assert found[1].test_id == "org.apache.ds.oracle.ProcessTest.exportKeepsTheRest"
    assert (found[1].error_type, found[1].file_path, found[1].line_number) == (
        "java.lang.NullPointerException", "org/apache/ds/api/utils/DependentParam.java", 61)
    assert found[1].traceback.splitlines()[0] == "at org.apache.ds.api.utils.DependentParam.addExportSpecialParam(DependentParam.java:61)"


def test_the_round_snapshot_reads_maven_counts_failures_and_build_failures():
    from graph.utils import build_test_run_snapshot

    oracle = ROUND.replace("Tests run: 337, Failures: 1, Errors: 1, Skipped: 1", "Tests run: 44, Failures: 1, Errors: 1, Skipped: 0")
    raw = "=== oracle: /opt/case_study/oracle ===\n" + oracle + "=== project test suite ===\n" + ROUND
    snapshot = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": raw})

    assert (snapshot.total_tests, snapshot.passed_tests, snapshot.failed_tests) == (336, 334, 2)
    assert snapshot.failure_kind == "test_failure" and len(snapshot.failures) == 2
    assert (snapshot.oracle.passed, snapshot.oracle.failed) == (42, 2)
    assert snapshot.oracle.failing_ids == ["org.apache.ds.oracle.ProcessTest.importResolvesIds",
                                           "org.apache.ds.oracle.ProcessTest.exportKeepsTheRest"]
    assert "importResolvesIds:387" in snapshot.feedback_tail

    broken = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": COMPILE})
    assert broken.failure_kind == "collection" and broken.collection_errors == 2 and broken.total_tests == 0
    assert [f.error_type for f in broken.failures] == ["CompilationError", "CompilationError"]
    assert "The build failed" in __import__("graph.utils", fromlist=["x"]).build_test_run_summary(broken)


def test_subagents_get_the_java_frames_of_the_top_failures():
    from graph.utils import build_test_run_snapshot, summarize_test_snapshot

    snapshot = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": ROUND})
    summary = summarize_test_snapshot(snapshot)

    assert any("DependentParam.java:61" in str(entry.get("traceback", "")) for entry in summary["failures"])


def test_a_test_compile_error_in_one_module_is_named_when_other_modules_ran():
    from graph.utils import build_test_run_snapshot, build_test_run_summary

    raw = COMPILE.replace("Tests run: 0, Failures: 0, Errors: 1, Skipped: 0", "Tests run: 178, Failures: 0, Errors: 1, Skipped: 1")
    snapshot = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": raw})

    assert build_test_run_summary(snapshot) == (
        "2 compiler error(s) kept a module's tests from running; 177 test(s) ran in the other modules.")


def test_the_fixer_is_told_the_build_failed_not_that_pytest_did():
    from graph.utils import build_test_run_snapshot, format_test_failures_as_directives

    snapshot = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": COMPILE})
    directives = format_test_failures_as_directives(snapshot)

    assert "The build failed with 2 error(s)" in directives and "pytest" not in directives


def test_a_module_that_did_not_build_is_not_counted_as_a_test_that_ran_and_failed():
    from graph.utils import build_test_run_snapshot

    raw = COMPILE.replace("Tests run: 0, Failures: 0, Errors: 1, Skipped: 0",
                          "[ERROR] Tests run: 153, Failures: 2, Errors: 0, Skipped: 0\n"
                          "Tests run: 153, Failures: 2, Errors: 1, Skipped: 0")
    partial = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": raw})
    broken = build_test_run_snapshot({"status": "success", "passed": False, "raw_output": COMPILE})

    assert (partial.total_tests, partial.passed_tests, partial.failed_tests) == (153, 151, 2)
    assert (broken.total_tests, broken.passed_tests, broken.failed_tests) == (0, 0, 0)
