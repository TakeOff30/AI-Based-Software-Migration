"""Run labelling, and how a pipeline outcome lands in the results row."""

import subprocess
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
        fixer_iterations=1, llm_calls=42, input_tokens=30000, output_tokens=4000,
    ))

    assert result["migration_succeeded"] is True
    assert result["pipeline_llm_calls"] == 42
    assert result["pipeline_input_tokens"] == 30000
    assert result["pipeline_output_tokens"] == 4000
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


def test_run_benchmark_fails_fast_on_bad_llm_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "bogus")
    monkeypatch.setattr(runner.task_loader, "load_tasks", lambda *a, **k: pytest.fail("tasks loaded"))

    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        runner.run_benchmark(limit=1)


def _record_events(monkeypatch: pytest.MonkeyPatch, *, chown_exit: int = 0) -> list[str]:
    """Order of docker commands, cache clearing and cleanup during one `_attempt_task`."""
    events: list[str] = []

    def fake_run(argv, **kwargs):
        if argv[:2] == ["docker", "rmi"]:
            events.append("rmi")
        elif "--entrypoint" in argv:
            events.append("chown")
            return subprocess.CompletedProcess(argv, chown_exit, "", "chown: denied")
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


def test_the_test_container_runs_as_root_like_the_benchmark_harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from models.input_layer import SBOMDiff

    seen = []
    monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(runner.sbom_adapter, "build_sbom_diff_from_task", lambda *a, **k: SBOMDiff())
    monkeypatch.setattr(
        runner.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")
    )

    spec = runner._build_migration_spec({"repo_name": "o/r"}, tmp_path, tmp_path, "img", "/work")
    runner._run_docker_verification("img", tmp_path, "/work")

    assert "--user" not in spec.test_command
    assert "--user" not in seen[0]


def test_the_clone_is_chowned_back_to_the_current_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    seen = []
    monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(
        runner.subprocess, "run", lambda argv, **kwargs: seen.append((argv, kwargs)) or subprocess.CompletedProcess(argv, 0, "", "")
    )

    assert runner._chown_clone_to_current_user("img", tmp_path, "/work") is True

    argv, kwargs = seen[0]
    assert argv == [
        "docker", "run", "--rm", "--entrypoint", "chown",
        "-v", f"{tmp_path.resolve()}:/work", "img",
        "-R", runner._CURRENT_UID_GID, "/work",
    ]
    assert kwargs["timeout"] == 300


def test_the_chown_mounts_the_host_path_in_compose_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    seen = []
    app = tmp_path / "app"
    clone = app / "workspace" / "repos" / "o__r"
    clone.mkdir(parents=True)
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/host/project")
    monkeypatch.setenv("PIPELINE_PROJECT_ROOT", str(app))
    monkeypatch.setenv("BENCH_WORKSPACE_DIR", "workspace/repos")
    monkeypatch.setattr(
        runner.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")
    )

    runner._chown_clone_to_current_user("img", clone, "/work")

    assert "/host/project/workspace/repos/o__r:/work" in seen[0]


def test_a_crashed_task_still_chowns_before_removing_the_image(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def crashed(*args, **kwargs):
        raise RuntimeError("child died")

    _stub_task_setup(monkeypatch, tmp_path, crashed)
    events = _record_events(monkeypatch)

    runner._attempt_task({"repo_name": "o/r"}, "m", "v", tmp_path)

    assert events == ["chown", "rmi", "cleanup"]


def test_a_successful_task_chowns_before_clearing_caches_and_again_before_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _stub_task_setup(monkeypatch, tmp_path, _succeeded)
    events = _record_events(monkeypatch)

    runner._attempt_task({"repo_name": "o/r"}, "m", "v", tmp_path)

    assert events == ["chown", "clear_caches", "verify", "chown", "rmi", "cleanup"]


def test_a_failed_chown_warns_and_cleanup_still_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
):
    def crashed(*args, **kwargs):
        raise RuntimeError("child died")

    _stub_task_setup(monkeypatch, tmp_path, crashed)
    events = _record_events(monkeypatch, chown_exit=1)

    runner._attempt_task({"repo_name": "o/r"}, "m", "v", tmp_path)

    assert events == ["chown", "rmi", "cleanup"]
    assert "chown" in capsys.readouterr().out.lower()


def test_occurrence_rows_keep_the_signature_change(tmp_path: Path):
    from models import CodeOccurrence, OccurrenceManifest

    row = CodeOccurrence(
        file_path=str(tmp_path / "app.py"), line_start=4, line_end=4, snippet="yaml.load(s)",
        package_name="PyYAML", api_call="load", api_path="yaml.load", api_status="kept",
        signature_change="`Loader` is now required",
    )
    manifest = OccurrenceManifest(occurrences=[row], search_summary="scan.", empty=False)

    [serialised] = runner._relative_occurrences(manifest, tmp_path)

    assert serialised["file"] == "app.py"
    assert serialised["signature_change"] == "`Loader` is now required"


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
