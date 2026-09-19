import json

from baseline.compare import build_comparison, mas_records
from baseline.report import load_per_repo, summarize
from baseline.tasks import load_tasks, parse_test_files


# --- fixtures / shared test data ---

# The verified split's real shape: 64 Easy, 30 Medium, 6 Hard.
SPLIT = {"Easy": 64, "Medium": 30, "Hard": 6}


def build_tasks(split: dict[str, int] = SPLIT) -> dict[str, dict]:
    tasks = {}
    for difficulty, count in split.items():
        for i in range(count):
            repo = f"owner/{difficulty.lower()}{i}"
            tasks[repo] = {"repo_name": repo, "difficulty": difficulty, "test_files": ""}
    return tasks


def build_records(tasks: dict[str, dict], passing: dict[str, int]) -> dict[str, dict]:
    """Mark the first ``passing[difficulty]`` repos of each stratum as passed."""
    seen: dict[str, int] = {}
    records = {}
    for repo, task in tasks.items():
        difficulty = task["difficulty"]
        index = seen.get(difficulty, 0)
        seen[difficulty] = index + 1
        records[repo] = {"passed": index < passing[difficulty], "prec": 0.0}
    return records


GOLD = """\
--- pkg/mod.py
+++ pkg/mod.py
@@ -3,3 +3,3 @@
 import os
-x = 1
+x = 2
"""

AGENT = """\
diff --git a/pkg/mod.py b/pkg/mod.py
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -3,3 +3,3 @@
 import os
-x = 1
+x = 2
diff --git a/conftest.py b/conftest.py
--- a/conftest.py
+++ b/conftest.py
@@ -1,2 +1,2 @@
 import pytest
-a = 1
+a = 2
"""


# --- summarize ---


def test_summarize_stratifies_over_the_whole_split():
    tasks = build_tasks()
    records = build_records(tasks, {"Easy": 51, "Medium": 13, "Hard": 2})

    summary = summarize(records, tasks)
    groups = summary["groups"]

    assert groups["overall"] == {
        "tasks": 100, "missing": 0, "pass_at_1": 0.66, "prec_at_1": 0.0,
    }
    assert groups["Easy"]["pass_at_1"] == round(51 / 64, 4)
    assert groups["Medium"]["pass_at_1"] == round(13 / 30, 4)
    assert groups["Hard"]["pass_at_1"] == round(2 / 6, 4)


def test_summarize_counts_a_task_with_no_record_as_a_miss():
    """Denominators are task counts, matching upstream's total_repos."""
    tasks = build_tasks({"Easy": 4})
    records = {"owner/easy0": {"passed": True, "prec": 1.0}}

    groups = summarize(records, tasks)["groups"]

    assert groups["overall"]["tasks"] == 4
    assert groups["overall"]["missing"] == 3
    assert groups["overall"]["pass_at_1"] == 0.25
    assert groups["Medium"] == {"tasks": 0, "missing": 0, "pass_at_1": 0.0, "prec_at_1": 0.0}


# --- load_per_repo ---


def test_load_per_repo_merges_dirs_with_later_attempts_winning(tmp_path):
    first, second = tmp_path / "attempt1", tmp_path / "attempt2"
    for path, success in ((first, False), (second, True)):
        path.mkdir()
        (path / "per_repo.jsonl").write_text(
            json.dumps({
                "repo_name": "owner/repo", "is_test_success": success,
                "prec": 0.5, "num_llm_calls": 7,
                "total_input_tokens": 10, "total_output_tokens": 2,
            }) + "\n"
        )

    records = load_per_repo([first, second])

    assert records["owner/repo"]["passed"] is True
    assert records["owner/repo"]["prec"] == 0.5


def test_load_per_repo_ignores_non_json_stdout_noise(tmp_path):
    experiment = tmp_path / "attempt1"
    experiment.mkdir()
    (experiment / "per_repo.jsonl").write_text(
        "Now working on ...: owner/repo\n"
        + json.dumps({"repo_name": "owner/repo", "is_test_success": True, "prec": 1.0})
        + "\n"
    )

    assert set(load_per_repo([experiment])) == {"owner/repo"}


# --- the multi-agent arm ---


def test_mas_records_score_pass_and_prec(tmp_path):
    tasks = {"owner/repo": {"repo_name": "owner/repo", "difficulty": "Easy", "test_files": ""}}
    results = tmp_path / "run.jsonl"
    results.write_text(json.dumps({
        "repo_name": "owner/repo", "docker_recheck_passed": True,
        "gold_patch": GOLD, "agent_diff": AGENT,
    }) + "\n")

    records = mas_records([results], tasks)

    assert records["owner/repo"]["passed"] is True
    # conftest.py is not declared as a test file here, so it counts against prec
    assert records["owner/repo"]["prec"] == 0.5


def test_mas_records_exclude_declared_test_files(tmp_path):
    tasks = {
        "owner/repo": {"repo_name": "owner/repo", "difficulty": "Easy", "test_files": "conftest.py"}
    }
    results = tmp_path / "run.jsonl"
    results.write_text(json.dumps({
        "repo_name": "owner/repo", "docker_recheck_passed": True,
        "gold_patch": GOLD, "agent_diff": AGENT,
    }) + "\n")

    assert mas_records([results], tasks)["owner/repo"]["prec"] == 1.0


def test_mas_records_treat_a_failed_task_as_unscored(tmp_path):
    tasks = {"owner/repo": {"repo_name": "owner/repo", "difficulty": "Easy", "test_files": ""}}
    results = tmp_path / "run.jsonl"
    results.write_text(json.dumps({
        "repo_name": "owner/repo", "docker_recheck_passed": None,
        "error": "boom",
    }) + "\n")

    records = mas_records([results], tasks)

    assert records["owner/repo"] == {
        "passed": False, "prec": 0.0,
        "num_llm_calls": None, "total_input_tokens": None, "total_output_tokens": None,
    }


# --- comparison ---


def test_build_comparison_keeps_labels_present_on_only_one_arm(tmp_path):
    tasks = build_tasks({"Easy": 1})
    results = tmp_path / "run.jsonl"
    results.write_text(json.dumps({"repo_name": "owner/easy0", "passed": True}) + "\n")

    comparison = build_comparison({}, {"Qwen": [results]}, tasks)

    assert set(comparison) == {"Qwen"}
    assert "baseline" not in comparison["Qwen"]
    assert comparison["Qwen"]["mas"]["groups"]["overall"]["pass_at_1"] == 1.0


# --- task file parsing ---


def test_parse_test_files_splits_the_comma_separated_field():
    assert parse_test_files({"test_files": "tests/a.py, tests/b.py"}) == {
        "tests/a.py", "tests/b.py",
    }
    assert parse_test_files({"test_files": ""}) == set()
    assert parse_test_files({}) == set()


def test_load_tasks_keys_on_repo_name(tmp_path):
    path = tmp_path / "tasks.jsonl"
    path.write_text(
        json.dumps({"repo_name": "a/b", "difficulty": "Easy"}) + "\n\n"
        + json.dumps({"repo_name": "c/d", "difficulty": "Hard"}) + "\n"
    )

    tasks = load_tasks(path)

    assert list(tasks) == ["a/b", "c/d"]
    assert tasks["c/d"]["difficulty"] == "Hard"
