from evaluation.metrics import (
    _extract_edits,
    compute_pass_at_1,
    compute_prec_at_1,
    result_passed,
)


# --- fixtures / shared test data ---

# Real gold/agent pair for jakemcaferty/insurapy, taken from
# evaluation/results/run_20260417_110947_ollama_chat_qwen3.5:cloud.jsonl.
# The gold patch carries bare repo-relative paths (``diff -Naur`` p0 style, the
# format the benchmark ships); the agent diff is ``git diff`` output with a/ b/
# prefixes. Both describe the same one-line edit.

INSURAPY_GOLD = """\
--- insurapy/mortality.py
+++ insurapy/mortality.py
@@ -46,7 +46,7 @@
                 x_i = 0
             if x_end < 0:
                 return 1
-            return np.product(self.px[x_i:x_end]) * self.npx(remain, x+n)
+            return np.prod(self.px[x_i:x_end]) * self.npx(remain, x+n)

     def nqx(self, n, x):
         return 1 - self.npx(n, x)
"""

INSURAPY_AGENT = """\
diff --git a/insurapy/mortality.py b/insurapy/mortality.py
index 0a39e7a..f8dca5b 100644
--- a/insurapy/mortality.py
+++ b/insurapy/mortality.py
@@ -46,7 +46,7 @@ class MortalityTable():
                 x_i = 0
             if x_end < 0:
                 return 1
-            return np.product(self.px[x_i:x_end]) * self.npx(remain, x+n)
+            return np.prod(self.px[x_i:x_end]) * self.npx(remain, x+n)

     def nqx(self, n, x):
         return 1 - self.npx(n, x)
"""

INSURAPY_RESULT = {
    "repo_name": "jakemcaferty/insurapy",
    "difficulty": "Easy",
    "related_modules": "numpy",
    "gold_patch": INSURAPY_GOLD,
    "agent_diff": INSURAPY_AGENT,
}

# An agent that edited both a source file and the repo's declared test file.
# Upstream's get_patch.sh drops the declared test files before scoring, so only
# the source edit belongs in the prec denominator.
ORDERING_GOLD = """\
--- ordering/models.py
+++ ordering/models.py
@@ -10,3 +10,3 @@
 class Order:
-    created = datetime.utcnow()
+    created = datetime.now(timezone.utc)
"""

ORDERING_AGENT = """\
diff --git a/ordering/models.py b/ordering/models.py
--- a/ordering/models.py
+++ b/ordering/models.py
@@ -10,3 +10,3 @@
 class Order:
-    created = datetime.utcnow()
+    created = datetime.now(timezone.utc)
diff --git a/conftest.py b/conftest.py
--- a/conftest.py
+++ b/conftest.py
@@ -1,3 +1,3 @@
 import pytest
-collect_ignore = []
+collect_ignore = ["build"]
"""

ORDERING_RESULT = {
    "repo_name": "Shokr/orderingSystem",
    "difficulty": "Easy",
    "related_modules": "builtin",
    "gold_patch": ORDERING_GOLD,
    "agent_diff": ORDERING_AGENT,
}


# --- _extract_edits ---


def test_extract_edits_strips_git_path_prefixes():
    """git diff headers say a/pkg/mod.py; the gold patch says pkg/mod.py."""
    assert set(_extract_edits(INSURAPY_AGENT)) == {"insurapy/mortality.py"}
    assert set(_extract_edits(INSURAPY_GOLD)) == {"insurapy/mortality.py"}


def test_extract_edits_names_a_new_file_by_its_new_path():
    diff = ("diff --git a/pkg/compat.py b/pkg/compat.py\nnew file mode 100644\n--- /dev/null\n+++ b/pkg/compat.py\n"
            "@@ -0,0 +1,2 @@\n+import any_llm\n+any_llm.x = 1\n")

    assert _extract_edits(diff) == {"pkg/compat.py": {0}}


def test_extract_edits_records_the_removed_source_line():
    assert _extract_edits(INSURAPY_GOLD) == {"insurapy/mortality.py": {49}}


# --- prec@1 ---


def test_prec_at_1_is_perfect_when_agent_matches_gold():
    """Before the path-prefix fix this scored 0.0: the line sets never intersected."""
    metrics = compute_prec_at_1([INSURAPY_RESULT])

    assert metrics["overall"] == 1.0
    assert metrics["by_difficulty"] == {"Easy": 1.0}


def test_prec_at_1_counts_test_file_edits_without_an_exclusion_list():
    metrics = compute_prec_at_1([ORDERING_RESULT])

    assert metrics["overall"] == 0.5


def test_prec_at_1_excludes_declared_test_files():
    """Match upstream get_patch.sh, which drops task["test_files"] before diffing."""
    metrics = compute_prec_at_1(
        [ORDERING_RESULT],
        test_files_by_repo={"Shokr/orderingSystem": {"conftest.py"}},
    )

    assert metrics["overall"] == 1.0


# --- pass@1 ---


def test_result_passed_reads_the_current_key():
    assert result_passed({"docker_recheck_passed": True}) is True
    assert result_passed({"docker_recheck_passed": False}) is False
    assert result_passed({"docker_recheck_passed": None}) is False


def test_result_passed_reads_the_legacy_key():
    """Files written before the docker_recheck_passed rename use "passed"."""
    assert result_passed({"passed": True}) is True
    assert result_passed({"passed": False}) is False


def test_pass_at_1_mixes_current_and_legacy_records():
    results = [
        {"docker_recheck_passed": True, "difficulty": "Easy", "related_modules": "numpy"},
        {"passed": True, "difficulty": "Easy", "related_modules": "numpy"},
        {"docker_recheck_passed": None, "difficulty": "Hard", "related_modules": "builtin"},
    ]

    metrics = compute_pass_at_1(results)

    assert metrics["overall"] == round(2 / 3, 4)
    assert metrics["by_difficulty"] == {"Easy": 1.0, "Hard": 0.0}
    assert metrics["by_module"] == {"numpy": 1.0, "builtin": 0.0}


# --- retrieval quality: occurrences vs gold-patch edit locations ---

from evaluation.metrics import compute_retrieval_quality, summarize_run  # noqa: E402


def _occ(file: str, start: int, end: int | None = None) -> dict:
    return {"file": file, "line_start": start, "line_end": end or start}


class TestComputeRetrievalQuality:
    def test_occurrence_near_a_gold_edit_counts_as_relevant_and_covers_it(self):
        # Gold edit is insurapy/mortality.py:49; an occurrence two lines away is
        # inside the default window, a second one in another file is noise.
        results = [
            {
                "repo_name": "r",
                "gold_patch": INSURAPY_GOLD,
                "occurrences": [_occ("insurapy/mortality.py", 47), _occ("insurapy/other.py", 3)],
            }
        ]
        quality = compute_retrieval_quality(results, window=3)

        assert quality["precision"] == 0.5
        assert quality["recall"] == 1.0
        assert quality["scored_tasks"] == 1
        assert quality["empty_manifests"] == 0

    def test_far_occurrence_is_irrelevant_and_edits_stay_uncovered(self):
        results = [
            {
                "repo_name": "r",
                "gold_patch": INSURAPY_GOLD,
                "occurrences": [_occ("insurapy/mortality.py", 10)],
            }
        ]
        quality = compute_retrieval_quality(results, window=3)

        assert quality["precision"] == 0.0
        assert quality["recall"] == 0.0

    def test_empty_manifest_scores_zero_recall_and_is_counted(self):
        results = [{"repo_name": "r", "gold_patch": INSURAPY_GOLD, "occurrences": []}]
        quality = compute_retrieval_quality(results)

        assert quality["recall"] == 0.0
        assert quality["empty_manifests"] == 1
        # No occurrences means precision is undefined for this task, not zero.
        assert quality["precision_tasks"] == 0

    def test_gold_edits_in_declared_test_files_are_ignored(self):
        results = [
            {
                "repo_name": "r",
                "gold_patch": INSURAPY_GOLD.replace("insurapy/mortality.py", "tests/test_m.py"),
                "occurrences": [],
                "test_files": ["tests/test_m.py"],
            }
        ]
        quality = compute_retrieval_quality(results)

        assert quality["scored_tasks"] == 0


def test_summarize_run_reports_duration_iterations_and_retrieval():
    results = [
        {
            "repo_name": "a",
            "docker_recheck_passed": True,
            "duration_seconds": 100.0,
            "pipeline_iterations": 1,
            "pipeline_input_tokens": 1000,
            "pipeline_output_tokens": 100,
            "gold_patch": INSURAPY_GOLD,
            "agent_diff": INSURAPY_AGENT,
            "occurrences": [_occ("insurapy/mortality.py", 49)],
        },
        {
            "repo_name": "b",
            "docker_recheck_passed": False,
            "error": "boom",
            "duration_seconds": 50.0,
            "pipeline_iterations": 3,
            "pipeline_input_tokens": 3000,
            "pipeline_output_tokens": 300,
            "gold_patch": INSURAPY_GOLD,
            "occurrences": [],
        },
        {
            "repo_name": "c",
            "docker_recheck_passed": None,
            "error": "task exceeded its budget of 3600s and was killed",
            "timed_out": True,
            "duration_seconds": 3600.0,
        },
    ]
    summary = summarize_run(results)

    assert summary["total"] == 3
    assert summary["passed"] == 1
    assert summary["errors"] == 1  # the timed-out row is not double-counted as an error
    assert summary["mean_duration_seconds"] == 1250.0
    assert summary["mean_iterations"] == 2.0
    assert summary["mean_input_tokens"] == 2000.0
    assert summary["mean_output_tokens"] == 200.0
    assert summary["timeouts"] == 1
    assert summary["retrieval"]["recall"] == 0.5


def test_retrieval_quality_scores_removed_rows_separately():
    # Two `removed` rows: one on the gold line, one elsewhere; `kept` rows are noise
    # the status column should let the migrator skip.
    results = [
        {
            "repo_name": "r",
            "gold_patch": INSURAPY_GOLD,
            "occurrences": [
                {**_occ("insurapy/mortality.py", 49), "api_status": "removed"},
                {**_occ("insurapy/other.py", 3), "api_status": "removed"},
                {**_occ("insurapy/other.py", 9), "api_status": "kept"},
                {**_occ("insurapy/other.py", 12)},
            ],
        }
    ]
    quality = compute_retrieval_quality(results, window=3)

    assert quality["precision"] == 0.25
    assert quality["removed_rows"] == 2
    assert quality["removed_precision"] == 0.5
    assert quality["removed_recall"] == 1.0
