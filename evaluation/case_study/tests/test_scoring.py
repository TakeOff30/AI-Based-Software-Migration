from pathlib import Path

from evaluation.case_study.scoring import (
    UsageRow,
    agent_edit_set,
    attribute_failure,
    manifest_sites,
    off_target_edits,
    parse_test_counts,
    recall,
    required_sites,
    rows_from_codeql,
    score_run,
    sites_touched,
    version_bump_complete,
)

DIFF = """--- a/pkg/client.py
+++ b/pkg/client.py
@@ -1,4 +1,4 @@
-import requests
+import httpx
 
 def fetch(url):
-    return requests.get(url)
+    return httpx.get(url)
--- a/pkg/other.py
+++ b/pkg/other.py
@@ -10,2 +10,2 @@
-x = 1
+x = 2
 y = 3
--- a/requirements.txt
+++ b/requirements.txt
@@ -1 +1 @@
-requests==2.31.0
+httpx==0.27.0
--- a/tests/test_client.py
+++ b/tests/test_client.py
@@ -1 +1 @@
-old
+new
"""


def test_rows_from_codeql_keeps_production_files_with_relative_paths(tmp_path: Path) -> None:
    rows = rows_from_codeql(
        [
            {"filePath": str(tmp_path / "pkg" / "client.py"), "startLine": "4", "endLine": "4", "memberName": "get"},
            {"filePath": str(tmp_path / "tests" / "test_client.py"), "startLine": "1", "endLine": "1", "memberName": "get"},
            {"filePath": "/elsewhere/x.py", "startLine": "1", "endLine": "1", "memberName": "get"},
        ],
        tmp_path,
        "pypi",
    )
    assert rows == [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")]


def test_recall_and_missed_sites_use_source_side_lines() -> None:
    required = required_sites([
        UsageRow(file="pkg/client.py", line_start=1, line_end=1, member="requests"),
        UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get"),
        UsageRow(file="pkg/missed.py", line_start=7, line_end=8, member="post"),
    ])
    agent = agent_edit_set(DIFF, "pypi")
    touched = sites_touched(required, agent)

    assert ("tests/test_client.py", 1) not in agent
    assert recall(touched, set(required)) == 2 / 3
    assert sorted(set(required) - touched) == [("pkg/missed.py", 7)]


def test_a_multi_line_use_is_one_site_hit_by_an_edit_on_any_of_its_lines() -> None:
    required = required_sites([
        UsageRow(file="api.py", line_start=10, line_end=14, member="get"),
        UsageRow(file="api.py", line_start=10, line_end=10, member="APIRouter"),
        UsageRow(file="api.py", line_start=12, line_end=12, member="Depends"),
    ])

    assert set(required) == {("api.py", 10), ("api.py", 12)}
    assert sites_touched(required, {("api.py", 13)}) == {("api.py", 10)}
    assert sites_touched(required, {("api.py", 12)}) == {("api.py", 10), ("api.py", 12)}


def test_off_target_excludes_imports_manifests_and_tests() -> None:
    required = {("pkg/client.py", 4)}
    assert off_target_edits(DIFF, required, "pypi") == [("pkg/other.py", 10)]


def test_manifest_sites_expand_ranges() -> None:
    assert manifest_sites([{"file": "a.py", "line_start": 3, "line_end": 5}]) == {("a.py", 3), ("a.py", 4), ("a.py", 5)}


def test_parse_test_counts_reads_the_suite_not_the_oracle_before_it() -> None:
    """dspy's baseline: the oracle errors, then the suite stops loading conftest and prints no summary."""
    output = ("=== oracle: its own test process ===\n1 error in 0.28s\n=== project test suite ===\n"
              "ImportError while loading conftest '/app/tests/conftest.py'.\n")

    assert parse_test_counts(output, "pypi").model_dump() == {"total": 0, "passed": 0, "failed": 0}


def test_parse_test_counts_pytest_and_surefire() -> None:
    assert parse_test_counts("=== 12 passed, 2 failed in 1.2s ===", "pypi").model_dump() == {"total": 14, "passed": 12, "failed": 2}
    surefire = "Tests run: 3, Failures: 0, Errors: 0, Skipped: 0\nResults:\nTests run: 40, Failures: 1, Errors: 2, Skipped: 3"
    assert parse_test_counts(surefire, "maven").model_dump() == {"total": 37, "passed": 34, "failed": 3}
    assert parse_test_counts("", "maven").total == 0


def test_version_bump_complete_requires_the_old_version_gone() -> None:
    upgraded = {"spring-core": ("5.3.0", "6.1.0")}
    assert version_bump_complete({"spring-core": "6.1.0"}, upgraded) is True
    assert version_bump_complete({"spring-core": "5.3.0"}, upgraded) is False
    # Absent from the twin SBOM = unknown, not incomplete.
    assert version_bump_complete({}, upgraded) is True


def test_attribution_table() -> None:
    assert attribute_failure(None, False, 0, single_agent=True) == "migrator"
    assert attribute_failure(None, True, 1, single_agent=True) == "incomplete_weak_suite"
    assert attribute_failure(0.3, False, 0) == "manifest"
    assert attribute_failure(0.9, False, 0) == "migrator"
    assert attribute_failure(0.9, True, 2) == "incomplete_weak_suite"
    assert attribute_failure(0.3, True, 0) == "suite_misses_sites"
    assert attribute_failure(1.0, True, 0) == "none"
    assert attribute_failure(None, True, 0) == "no_reference"


def test_score_run_counts_sites_not_lines() -> None:
    rows = [
        UsageRow(file="pkg/client.py", line_start=4, line_end=6, member="get"),
        UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="requests"),
    ]
    scores = score_run(
        ecosystem="pypi", migration_type="substitution", required_rows=rows, residual_rows=rows,
        manifest_rows=[{"file": "pkg/client.py", "line_start": 5, "line_end": 5}], diff_text=DIFF,
        full_suite_pass=False, baseline_output="", final_output="", twin_versions=None, upgraded={},
    )
    assert scores.r_size == 1 and scores.residual_refs == 1
    assert scores.call_site_recall == 1.0 and scores.manifest_recall == 1.0


def test_score_run_substitution_lands_only_without_residual_references() -> None:
    required = [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")]
    common = dict(
        ecosystem="pypi", migration_type="substitution", required_rows=required,
        manifest_rows=[{"file": "pkg/client.py", "line_start": 4, "line_end": 4}], diff_text=DIFF,
        full_suite_pass=True, baseline_output="3 passed", final_output="3 passed", twin_versions=None, upgraded={},
    )
    clean = score_run(residual_rows=[], **common)
    leftover = score_run(residual_rows=required, **common)

    assert clean.landed is True and clean.attribution == "none" and clean.call_site_recall == 1.0
    assert leftover.landed is False and leftover.attribution == "incomplete_weak_suite"
    assert clean.off_target_edits == [("pkg/other.py", 10)]


def test_test_count_is_checked_against_the_reference_when_the_baseline_breaks() -> None:
    # In the target environment the old imports fail, so the baseline counts no tests;
    # the reference count from the untouched environment is the bar.
    common = dict(
        ecosystem="pypi", migration_type="substitution", required_rows=[], residual_rows=[],
        manifest_rows=[], diff_text="", full_suite_pass=True,
        baseline_output="10 errors in 1.5s", twin_versions=None, upgraded={},
    )
    short = score_run(final_output="160 passed", reference_tests=169, **common)
    full = score_run(final_output="169 passed", reference_tests=169, **common)

    assert short.test_count_non_decreasing is False and short.landed is False
    assert full.test_count_non_decreasing is True and full.landed is True


def test_version_bump_does_not_read_remaining_uses_as_leftovers() -> None:
    required = [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")]
    scores = score_run(
        ecosystem="pypi", migration_type="version", required_rows=required, residual_rows=required,
        manifest_rows=[{"file": "pkg/client.py", "line_start": 4, "line_end": 4}], diff_text="",
        full_suite_pass=True, baseline_output="3 passed", final_output="3 passed",
        twin_versions={"requests": "2.32.0"}, upgraded={"requests": ("2.31.0", "2.32.0")},
    )
    assert scores.residual_refs == 1            # still reported as exposure
    assert scores.outgoing_removed is True and scores.landed is True
    assert scores.attribution == "none"


def test_pytest_counts_read_failures_listed_before_passes():
    """nanobot pilot 4: pytest printed '1 failed, 594 passed' and the score recorded 0 failed."""
    from evaluation.case_study.scoring import parse_test_counts

    out = "FAILED tests/a.py::t\n1 failed, 594 passed, 1 deselected, 4 warnings in 38.69s\n"
    collection = "ERROR tests/b.py\n!!!! Interrupted: 3 errors during collection !!!!\n1 deselected, 3 errors in 1.05s\n"

    counts = parse_test_counts(out, "pypi")
    assert (counts.total, counts.passed, counts.failed) == (595, 594, 1)
    broken = parse_test_counts(collection, "pypi")
    assert (broken.total, broken.passed, broken.failed) == (3, 0, 3)


def _oracle(passed: int, expected: int = 19, exact: bool = True):
    from evaluation.case_study.oracle import OracleScore

    return OracleScore(expected=expected, passed=passed, collected_exactly=exact, ran=True)


ORACLE_COMMON = dict(
    ecosystem="pypi", migration_type="substitution",
    required_rows=[UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")], residual_rows=[],
    manifest_rows=[], diff_text=DIFF, baseline_output="", final_output="700 passed", twin_versions=None, upgraded={},
)


def test_success_is_every_oracle_test_passing_and_no_regression_outside_the_library_tests() -> None:
    clean = score_run(full_suite_pass=False, oracle=_oracle(19), regressions=[], regression_set_size=600, **ORACLE_COMMON)
    regressed = score_run(full_suite_pass=True, oracle=_oracle(19), regressions=["tests/t.py::a"], regression_set_size=600,
                          **ORACLE_COMMON)
    partial = score_run(full_suite_pass=True, oracle=_oracle(18), regressions=[], regression_set_size=600, **ORACLE_COMMON)
    padded = score_run(full_suite_pass=True, oracle=_oracle(19, exact=False), regressions=[], regression_set_size=600,
                       **ORACLE_COMMON)

    assert (clean.success, clean.landed, clean.success_basis) == (True, True, "oracle_and_regressions")
    assert clean.full_suite_pass is False and (clean.oracle_passed, clean.oracle_total) == (19, 19)
    assert (regressed.success, regressed.landed, regressed.regressions) == (False, False, ["tests/t.py::a"])
    assert (partial.success, partial.oracle_pass, partial.landed) == (False, False, False)
    assert (padded.success, padded.landed) == (False, False)


def test_success_is_unknown_without_a_reference_run() -> None:
    scores = score_run(full_suite_pass=True, oracle=_oracle(19), regressions=None, **ORACLE_COMMON)
    assert scores.success is None and scores.landed is False


def test_a_failed_oracle_is_a_failure_even_when_the_suite_wrote_no_report() -> None:
    # A Java tree that does not compile runs no test: no suite report, so no regressions to count.
    scores = score_run(full_suite_pass=False, oracle=_oracle(0), regressions=None, **ORACLE_COMMON)
    assert scores.success is False and scores.landed is False


def test_landed_needs_the_outgoing_library_gone() -> None:
    common = {**ORACLE_COMMON, "residual_rows": ORACLE_COMMON["required_rows"]}
    scores = score_run(full_suite_pass=True, oracle=_oracle(19), regressions=[], **common)
    assert scores.success is True and scores.outgoing_removed is False and scores.landed is False


def test_call_site_recall_counts_direct_uses_and_reports_flow_derived_ones_apart() -> None:
    rows = [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get"),
            UsageRow(file="pkg/client.py", line_start=20, line_end=20, member="choices", direct=False)]
    scores = score_run(**{**ORACLE_COMMON, "required_rows": rows}, full_suite_pass=True)

    assert (scores.r_size, scores.r_direct, scores.r_flow) == (2, 1, 1)
    assert scores.call_site_recall == 1.0 and scores.flow_site_recall == 0.0
    assert scores.missed_sites == []


def test_the_single_agent_arm_gets_no_manifest_metrics_and_its_test_edits_are_counted() -> None:
    from models.testing import TestEditRecord

    edits = [TestEditRecord(wave=1, file_path="tests/conftest.py", verdict="rejected", reasons=["sys_modules_write"]),
             TestEditRecord(wave=1, file_path="tests/test_lm.py", verdict="accepted")]
    restored = [TestEditRecord(wave=0, file_path="pytest.ini", verdict="rejected", reasons=["pytest_config"])]
    scores = score_run(full_suite_pass=False, oracle=_oracle(3), regressions=[], harness="gemini-cli",
                       test_edits=edits, restored=restored, **ORACLE_COMMON)

    assert scores.manifest_recall is None and scores.attribution == "migrator"
    assert scores.test_edits["accepted"] == 1 and scores.test_edits["rejected"] == 1
    assert scores.test_edits["restored_by_harness"] == 1
    assert scores.test_edits["by_reason"] == {"sys_modules_write": 1, "pytest_config": 1}
    assert [v["file_path"] for v in scores.test_edits["verdicts"]] == ["tests/conftest.py", "tests/test_lm.py", "pytest.ini"]


def test_a_subject_without_oracle_falls_back_to_the_full_suite() -> None:
    scores = score_run(full_suite_pass=True, **ORACLE_COMMON)
    assert (scores.success, scores.success_basis, scores.oracle_pass) == (True, "full_suite", None)


def test_an_import_wrapped_in_try_except_import_error_is_not_off_target() -> None:
    diff = """--- a/pkg/client.py
+++ b/pkg/client.py
@@ -1,3 +1,6 @@
-import litellm
+try:
+    import any_llm
+except ImportError:  # optional dependency
+    any_llm = None
 
 x = 1
"""
    assert off_target_edits(diff, set(), "pypi") == []


def test_a_java_import_block_with_a_removed_blank_line_is_not_off_target() -> None:
    from evaluation.case_study.scoring import off_target_edits

    diff = """diff --git a/m/src/main/java/a/U.java b/m/src/main/java/a/U.java
--- a/m/src/main/java/a/U.java
+++ b/m/src/main/java/a/U.java
@@ -1,6 +1,5 @@
 package a;
 import a.b.C;
-import com.alibaba.fastjson.JSON;
-
-import com.google.common.reflect.TypeToken;
+import com.fasterxml.jackson.core.type.TypeReference;
+import com.fasterxml.jackson.databind.ObjectMapper;
 class U {}
"""
    assert off_target_edits(diff, set(), "maven") == []


def test_surefire_counts_leave_out_skipped_tests_and_never_go_below_zero() -> None:
    from evaluation.case_study.scoring import parse_test_counts

    assert parse_test_counts("Tests run: 331, Failures: 0, Errors: 0, Skipped: 1\n", "maven").model_dump() == {
        "total": 330, "passed": 330, "failed": 0}
    assert parse_test_counts("Tests run: 0, Failures: 0, Errors: 1, Skipped: 0\n", "maven").passed == 0
