"""Run labelling, and how a pipeline outcome lands in the results row."""

from pathlib import Path

import pytest

from evaluation import timemachine_runner as runner


def test_image_tag_is_scoped_by_variant():
    task = {"repo_name": "Shokr/orderingSystem"}

    assert runner._image_tag(task, "orchestrator") == "timemachine_shokr__orderingsystem_orchestrator"
    assert runner._image_tag(task, "ablation") != runner._image_tag(task, "orchestrator")


def test_variant_comes_from_env_with_a_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BENCH_VARIANT", raising=False)
    assert runner._variant() == "orchestrator"

    monkeypatch.setenv("BENCH_VARIANT", "baseline_off")
    assert runner._variant() == "baseline_off"


def test_workspace_dir_comes_from_env_with_a_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BENCH_WORKSPACE_DIR", raising=False)
    assert runner._workspace_dir() == Path("workspace/repos")

    monkeypatch.setenv("BENCH_WORKSPACE_DIR", "workspace/repos_b")
    assert runner._workspace_dir() == Path("workspace/repos_b")



def test_a_successful_outcome_sets_passed_and_the_budget_fields():
    from evaluation.timemachine_runner import _apply_outcome_to_result
    from models import MigrationOutcome

    result: dict = {"migration_succeeded": False}
    _apply_outcome_to_result(result, MigrationOutcome(
        status="success", tests_passed=True, wave=2, reviewer_rounds=1,
        fixer_iterations=1, llm_calls=42,
    ))

    assert result["migration_succeeded"] is True
    assert result["pipeline_llm_calls"] == 42
    assert result["pipeline_budget_exceeded"] is None


def test_an_abort_records_the_reason_and_the_exhausted_budget():
    from evaluation.timemachine_runner import _apply_outcome_to_result
    from models import MigrationOutcome

    result: dict = {}
    _apply_outcome_to_result(result, MigrationOutcome(
        status="abort", tests_passed=False, abort_reason="Tests still failing after apply.",
        wave=1, reviewer_rounds=0, fixer_iterations=2, llm_calls=10,
        budget_exceeded="fixer_iterations",
    ))

    assert result["migration_succeeded"] is False
    assert result["pipeline_status"] == "abort"
    assert result["abort_reason"] == "Tests still failing after apply."
    assert result["pipeline_budget_exceeded"] == "fixer_iterations"


def test_agent_migrated_tests_mode_keeps_only_tasks_with_a_test_patch():
    tasks = [{"repo_name": "a", "test_patch": "--- t\n"}, {"repo_name": "b", "test_patch": ""}, {"repo_name": "c"}]

    assert [t["repo_name"] for t in runner.select_tasks(tasks, agent_migrates_tests=True)] == ["a"]
    assert runner.select_tasks(tasks, agent_migrates_tests=False) == tasks


def test_agent_migrated_tests_mode_lets_the_migrator_edit_test_harness_code(tmp_path: Path):
    task = {"repo_name": "org/proj", "dependency_versions": "", "related_modules": "numpy"}
    spec = runner._build_migration_spec(task, tmp_path, tmp_path, "img", "/work", agent_migrates_tests=True)

    assert spec.test_edit_policy == "harness_only"
    assert runner._build_migration_spec(task, tmp_path, tmp_path, "img", "/work").test_edit_policy == "forbid"
