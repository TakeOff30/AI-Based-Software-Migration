"""Run labelling, and how a pipeline outcome lands in the results row."""

import subprocess
from pathlib import Path

import pytest

from evaluation import timemachine_runner as runner


def test_agent_migrated_tests_mode_keeps_only_tasks_with_a_test_patch():
    tasks = [{"repo_name": "a", "test_patch": "--- t\n"}, {"repo_name": "b", "test_patch": ""}, {"repo_name": "c"}]

    assert [t["repo_name"] for t in runner.select_tasks(tasks, agent_migrates_tests=True)] == ["a"]
    assert runner.select_tasks(tasks, agent_migrates_tests=False) == tasks


def test_agent_migrated_tests_mode_lets_the_migrator_edit_test_harness_code(tmp_path: Path):
    task = {"repo_name": "org/proj", "dependency_versions": "", "related_modules": "numpy"}
    spec = runner._build_migration_spec(task, tmp_path, tmp_path, "img", "/work", agent_migrates_tests=True)

    assert spec.test_edit_policy == "harness_only"
    assert runner._build_migration_spec(task, tmp_path, tmp_path, "img", "/work").test_edit_policy == "forbid"


def _stub_task_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pipeline_result) -> None:
    from tests.conftest import minimal_migration_spec

    monkeypatch.setattr(runner.task_loader, "prepare_task_repo", lambda task, ws, **kwargs: (tmp_path, tmp_path))
    monkeypatch.setattr(runner, "_commit_baseline", lambda path: None)
    monkeypatch.setattr(runner, "_build_docker_image", lambda task, path, variant: ("img", "/work"))
    monkeypatch.setattr(runner, "_build_migration_spec", lambda *args, **kwargs: minimal_migration_spec())
    monkeypatch.setattr(runner, "_cleanup_task_worktrees", lambda *args: None)
    monkeypatch.setattr(
        runner.subprocess, "run", lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "", "")
    )
    monkeypatch.setattr(runner, "run_in_subprocess", pipeline_result)


def test_a_task_killed_at_its_time_limit_is_marked_timed_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from evaluation.pipeline_subprocess import TaskTimeout

    def killed(*args, **kwargs):
        raise TaskTimeout("task exceeded its budget of 3600s and was killed")

    monkeypatch.setenv("BENCH_TASK_TIMEOUT_SECONDS", "3600")
    _stub_task_setup(monkeypatch, tmp_path, killed)

    result = runner._attempt_task({"repo_name": "o/r"}, "m", "v", tmp_path)

    assert result["timed_out"] is True
    assert result["duration_seconds"] == 3600
    assert result["migration_succeeded"] is False
    assert "3600s" in result["error"]


def test_a_task_failing_for_another_reason_is_not_marked_timed_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def crashed(*args, **kwargs):
        raise RuntimeError("docker build failed")

    _stub_task_setup(monkeypatch, tmp_path, crashed)

    result = runner._attempt_task({"repo_name": "o/r"}, "m", "v", tmp_path)

    assert result["timed_out"] is False
    assert result["error"] == "docker build failed"


@pytest.mark.parametrize("field", ["error", "abort_reason"])
def test_credit_exhaustion_stops_the_run_instead_of_recording_a_failure(monkeypatch: pytest.MonkeyPatch, field):
    row = {"repo_name": "o/r", "error": None, "abort_reason": None}
    row[field] = "Error code: 402 - {'error': {'message': 'Insufficient credits', 'code': 402}}"
    monkeypatch.setattr(runner, "_attempt_task", lambda *args: row)

    with pytest.raises(runner.CreditsExhausted):
        runner._run_task({"repo_name": "o/r"}, "m", "v", Path("."))


def _record_events(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Order of docker commands, cache clearing and cleanup during one `_attempt_task`."""
    events: list[str] = []

    def fake_run(argv, **kwargs):
        if argv[:2] == ["docker", "rmi"]:
            events.append("rmi")
        elif "--entrypoint" in argv:
            events.append("chown")
        elif argv[:2] == ["docker", "run"]:
            events.append("verify")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "clear_test_caches", lambda path: events.append("clear_caches"))
    monkeypatch.setattr(runner, "_cleanup_task_worktrees", lambda *args: events.append("cleanup"))
    monkeypatch.setattr(runner, "_capture_agent_diff", lambda path: "")
    return events


def _succeeded(*args, **kwargs) -> dict:
    from models import MigrationOutcome, PipelineOutcome

    return PipelineOutcome(
        outcome=MigrationOutcome(status="success", tests_passed=True, wave=1, reviewer_rounds=1,
                                 fixer_iterations=1, llm_calls=3),
        duration_seconds=12.0,
    ).model_dump(mode="json")


def test_a_successful_task_chowns_before_clearing_caches_and_again_before_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _stub_task_setup(monkeypatch, tmp_path, _succeeded)
    events = _record_events(monkeypatch)

    runner._attempt_task({"repo_name": "o/r"}, "m", "v", tmp_path)

    assert events == ["chown", "clear_caches", "verify", "chown", "rmi", "cleanup"]


def test_a_hung_verification_fails_after_its_limit_and_its_container_is_removed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """andela-sjames/timed-lru-cache's suite hung the re-check for 43 minutes; the run waited with it."""
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output="....", stderr="")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    passed, output = runner._run_docker_verification("img", tmp_path, "/work")

    run_argv, run_kwargs = calls[0]
    name = run_argv[run_argv.index("--name") + 1]
    assert run_kwargs["timeout"] == runner.VERIFICATION_TIMEOUT_SECONDS
    assert passed is False and "timed out" in output
    assert ["docker", "rm", "-f", name] in [argv for argv, _ in calls[1:]]
