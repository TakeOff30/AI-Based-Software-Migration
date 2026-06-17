"""Unit tests for FreshBrew evaluation integration."""

import importlib
import sys
import types
from pathlib import Path
import pytest
import yaml

from evaluation.freshbrew.constants import FRESHBREW_ROOT, SOURCE_MIRROR_DIRNAME
from evaluation.freshbrew.docker_utils import (
    docker_maven_command,
    docker_verify_command,
    host_bind_mount_path,
    image_tag,
)
from evaluation.freshbrew_adapter import build_jdk_sbom_diff, build_migration_spec, ensure_source_mirror
from models import Blackboard, OccurrenceManifest
from utils.budget_tracker import BudgetTracker


class TestBuildJdkSbomDiff:
    def test_single_java_runtime_upgrade(self):
        diff = build_jdk_sbom_diff("8", "17")
        assert set(diff.upgraded) == {"java-runtime"}
        assert diff.upgraded["java-runtime"].from_version == "8"
        assert diff.upgraded["java-runtime"].to_version == "17"
        assert "java-runtime" in diff.breaking_candidates


class TestEnsureSourceMirror:
    def test_creates_sibling_mirror_without_git(self, tmp_path: Path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "pom.xml").write_text("<project/>", encoding="utf-8")
        (repo / ".git").mkdir()

        mirror = ensure_source_mirror(repo)

        assert mirror.name == SOURCE_MIRROR_DIRNAME
        assert mirror.parent == tmp_path
        assert (mirror / "pom.xml").read_text(encoding="utf-8") == "<project/>"
        assert not (mirror / ".git").exists()


class TestBuildMigrationSpec:
    def test_paths_and_test_command(self, tmp_path: Path):
        repo = tmp_path / "workspace" / "demo"
        repo.mkdir(parents=True)
        (repo / "pom.xml").write_text("<project/>", encoding="utf-8")

        spec = build_migration_spec(repo, 17, source_jdk=8)

        assert spec.target_repo_path.resolve() == repo.resolve()
        assert spec.source_repo_path.name == SOURCE_MIRROR_DIRNAME
        assert spec.python_executable is None
        assert "freshbrew-maven:17" in spec.test_command
        assert "verify" in spec.test_command
        assert spec.sbom_diff.upgraded["java-runtime"].to_version == "17"
        assert spec.task_prompt is not None
        assert "FreshBrew JDK migration task" in spec.task_prompt
        assert "JDK 17" in spec.task_prompt


class TestFreshBrewOrchestratorTaskPrompt:
    def test_prompt_includes_migration_guidance_and_zero_tests(self):
        from evaluation.freshbrew.orchestrator_task_prompt import build_freshbrew_orchestrator_task_prompt

        prompt = build_freshbrew_orchestrator_task_prompt(17, source_jdk=8)

        assert "FreshBrew JDK migration task" in prompt
        assert "JDK 17" in prompt
        assert "JDK 8" in prompt
        assert "Objectives" in prompt
        assert "Execution rules" in prompt
        assert "total_tests: 0" in prompt
        assert "build failure" in prompt.lower()
        assert "java-runtime" in prompt
        assert "pom.xml" in prompt
        assert "maven-compiler-plugin" in prompt


class TestCodeReviewerForFreshBrew:
    def test_invoke_code_reviewer_runs_llm_for_jdk_migration(self, tmp_path: Path, monkeypatch):
        from graph.orchestrator_delegate import invoke_code_reviewer

        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "pom.xml").write_text("<project/>", encoding="utf-8")
        spec = build_migration_spec(repo, 17, source_jdk=8)
        board = Blackboard(spec=spec)
        tracker = BudgetTracker(board)
        invoked: list[str] = []

        def _fake_repair(_agent, **_kwargs):
            invoked.append("agent")
            return OccurrenceManifest(
                occurrences=[],
                search_summary="searched pom files",
                empty=True,
                coverage="complete",
                uncovered_packages=[],
            )

        monkeypatch.setattr(
            "graph.orchestrator_delegate._invoke_agent_with_structured_repair",
            _fake_repair,
        )
        monkeypatch.setattr("graph.orchestrator_delegate.create_agent", lambda **_kwargs: object())

        result = invoke_code_reviewer(board, tracker)

        assert invoked == ["agent"]
        assert "fast_path" not in result
        assert result["subagent"] == "code-reviewer-agent"


class TestPipelineOutcomeParsing:
    def test_extract_migration_outcome_from_trailing_json_line(self):
        from evaluation.freshbrew.pipeline_outcome import extract_migration_outcome, summarize_pipeline_outcome

        stdout = (
            "Starting migration orchestrator pipeline...\n"
            "=== PIPELINE OUTCOME ===\n"
            '{"status": "abort", "tests_passed": false, "abort_reason": "Maximum fixer iterations (5) reached."}\n'
        )
        outcome = extract_migration_outcome(stdout)
        assert outcome is not None
        assert outcome["status"] == "abort"
        summary = summarize_pipeline_outcome(outcome)
        assert summary["abort_reason"] == "Maximum fixer iterations (5) reached."

    def test_short_agent_error_uses_abort_reason(self):
        from evaluation.freshbrew.pipeline_outcome import short_agent_error

        stdout = 'noise\n{"status": "abort", "abort_reason": "Tests still failing after apply.", "budget_exceeded": null}\n'
        message = "Pipeline subprocess failed (exit 1): " + ("x" * 2000)
        short = short_agent_error(message, stdout=stdout)
        assert "Tests still failing after apply." in short
        assert len(short) < 200


class TestResultPersistence:
    def test_save_job_results_writes_failure_summary(self, tmp_path: Path):
        from pydantic import BaseModel

        from evaluation.freshbrew.result_persistence import result_yaml_is_valid, save_job_results

        class FakeJobCfg(BaseModel):
            repo_name: str

        class FakeJobResult(BaseModel):
            run_success: bool
            error: str | None = None
            migration_result: object | None = None

        job_cfg = FakeJobCfg(repo_name="org/repo")
        job_result = FakeJobResult(run_success=False, error="Pipeline subprocess failed")

        save_job_results(job_cfg, job_result, tmp_path / "job_results")

        result_dir = tmp_path / "job_results" / "org_repo"
        result_path = result_dir / "result.yaml"
        assert result_yaml_is_valid(result_path)
        payload = yaml.safe_load(result_path.read_text(encoding="utf-8"))
        assert payload["run_success"] is False
        assert payload["error"] == "Pipeline subprocess failed"
        assert (result_dir / "stderr.log").read_text(encoding="utf-8") == "Pipeline subprocess failed"

    def test_result_yaml_is_valid_rejects_empty_file(self, tmp_path: Path):
        from evaluation.freshbrew.result_persistence import result_yaml_is_valid

        result_path = tmp_path / "result.yaml"
        result_path.write_text("", encoding="utf-8")
        assert result_yaml_is_valid(result_path) is False

    def test_save_job_results_writes_timeout_message(self, tmp_path: Path):
        from pydantic import BaseModel

        from evaluation.freshbrew.result_persistence import save_job_results

        class FakeJobCfg(BaseModel):
            repo_name: str

        class FakeJobResult(BaseModel):
            run_success: bool
            error: str | None = None
            migration_result: object | None = None

        job_cfg = FakeJobCfg(repo_name="timed/out")
        job_result = FakeJobResult(run_success=False, error="Job timed out after 2400 seconds")

        save_job_results(job_cfg, job_result, tmp_path / "job_results")

        result_path = tmp_path / "job_results" / "timed_out" / "result.yaml"
        payload = yaml.safe_load(result_path.read_text(encoding="utf-8"))
        assert payload["run_success"] is False
        assert "timed out" in payload["error"]


class TestFreshBrewRunner:
    def test_passes_timeout_to_eval_runner(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        captured: dict[str, int] = {}

        class FakeValidator:
            def validate(self, target_jdk_version: int) -> bool:
                return True

        class FakeEvalRunner:
            def __init__(self, *, concurrency: int, timeout_seconds: int) -> None:
                captured["concurrency"] = concurrency
                captured["timeout_seconds"] = timeout_seconds

            def run(self, dataset_path: Path, agent_config_path: Path, **kwargs):
                captured["max_examples"] = kwargs["max_examples"]
                captured["experiment_root_dir"] = kwargs["experiment_root_dir"]
                captured["experiment_name"] = kwargs.get("experiment_name")
                return tmp_path / "experiment"

        fake_pipeline_agent = types.ModuleType("evaluation.freshbrew.pipeline_agent")
        fake_pipeline_agent.patch_worker_backend = lambda **_: None
        fake_dockerized_maven = types.ModuleType("evaluation.freshbrew.dockerized_maven")
        fake_dockerized_maven.patch_maven_backend = lambda: None
        fake_result_persistence = types.ModuleType("evaluation.freshbrew.result_persistence")
        fake_result_persistence.FreshbrewEvalRunner = FakeEvalRunner
        fake_result_persistence.patch_result_persistence = lambda: None
        fake_java_migration = types.ModuleType("java_migration")
        fake_java_migration_eval = types.ModuleType("java_migration.eval")
        fake_eval_runner = types.ModuleType("java_migration.eval.eval_runner")
        fake_eval_runner.EvalRunner = FakeEvalRunner
        monkeypatch.setitem(sys.modules, "evaluation.freshbrew.dockerized_maven", fake_dockerized_maven)
        monkeypatch.setitem(sys.modules, "evaluation.freshbrew.pipeline_agent", fake_pipeline_agent)
        monkeypatch.setitem(sys.modules, "evaluation.freshbrew.result_persistence", fake_result_persistence)
        monkeypatch.setitem(sys.modules, "java_migration", fake_java_migration)
        monkeypatch.setitem(sys.modules, "java_migration.eval", fake_java_migration_eval)
        monkeypatch.setitem(sys.modules, "java_migration.eval.eval_runner", fake_eval_runner)
        sys.modules.pop("evaluation.freshbrew.runner", None)
        freshbrew_runner_module = importlib.import_module("evaluation.freshbrew.runner")
        monkeypatch.setattr(freshbrew_runner_module, "DockerEnvironmentValidator", FakeValidator)
        monkeypatch.setattr(freshbrew_runner_module, "apply_freshbrew_patches", lambda **_: None)

        experiment_root = tmp_path / "experiments"
        result = freshbrew_runner_module.run_freshbrew_evaluation(
            tmp_path / "dataset.yaml",
            tmp_path / "agent.yaml",
            target_jdk_version=17,
            concurrency=2,
            timeout_seconds=2400,
            max_examples=3,
            experiment_root_dir=experiment_root,
            experiment_name="2026-06-10/20-13-32-intelligent-volhard",
        )

        assert result == tmp_path / "experiment"
        assert captured == {
            "concurrency": 2,
            "timeout_seconds": 2400,
            "max_examples": 3,
            "experiment_root_dir": experiment_root,
            "experiment_name": "2026-06-10/20-13-32-intelligent-volhard",
        }

    def test_cli_passes_experiment_name(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        captured: dict[str, object] = {}

        def _fake_run_freshbrew_evaluation(*_args, **kwargs):
            captured.update(kwargs)
            return tmp_path / "experiment"

        monkeypatch.setattr("evaluation.freshbrew_runner.run_freshbrew_evaluation", _fake_run_freshbrew_evaluation)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "freshbrew_runner.py",
                "--jdk",
                "17",
                "--dataset",
                str(tmp_path / "dataset.yaml"),
                "--experiment-root",
                str(tmp_path / "experiments"),
                "--experiment-name",
                "2026-06-11/08-30-00-my-run",
            ],
        )

        import evaluation.freshbrew_runner as freshbrew_runner_module

        assert freshbrew_runner_module.main() == 0
        assert captured["experiment_name"] == "2026-06-11/08-30-00-my-run"
        assert captured["experiment_root_dir"] == (tmp_path / "experiments").resolve()


class TestDockerUtils:
    def test_image_tag(self):
        assert image_tag(17) == "freshbrew-maven:17"

    def test_host_bind_mount_path_maps_container_to_host(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("HOST_PROJECT_ROOT", str(tmp_path / "host"))
        monkeypatch.setenv("PIPELINE_PROJECT_ROOT", "/app")
        container_repo = Path("/app/benchmark/freshbrew/data/experiments/repo/demo")
        host_path = host_bind_mount_path(container_repo)
        assert host_path == (tmp_path / "host" / "benchmark/freshbrew/data/experiments/repo/demo").resolve()

    def test_host_bind_mount_path_without_env_returns_resolved(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)
        repo = tmp_path / "repo"
        repo.mkdir()
        assert host_bind_mount_path(repo) == repo.resolve()

    def test_docker_maven_command_uses_host_path_and_named_m2_volume(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("HOST_PROJECT_ROOT", str(tmp_path / "host"))
        monkeypatch.setenv("PIPELINE_PROJECT_ROOT", "/app")
        monkeypatch.setenv("FRESHBREW_M2_DOCKER_VOLUME", "freshbrew_m2")
        repo = Path("/app/workspace/demo")
        cmd = docker_maven_command(repo, 17, ["verify", "--batch-mode"])
        assert "freshbrew_m2:/root/.m2" in cmd
        assert f"{tmp_path / 'host' / 'workspace' / 'demo'}:/work" in cmd
        assert "freshbrew-maven:17" in cmd

    def test_docker_maven_command_passes_pipeline_user(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("PIPELINE_UID", "1001")
        monkeypatch.setenv("PIPELINE_GID", "1001")
        repo = tmp_path / "repo"
        repo.mkdir()
        cmd = docker_maven_command(repo, 17, ["verify", "--batch-mode"])
        assert "--user" in cmd
        assert "1001:1001" in cmd

    def test_docker_maven_command_includes_mounts_without_dood(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)
        monkeypatch.delenv("FRESHBREW_M2_DOCKER_VOLUME", raising=False)
        repo = tmp_path / "repo"
        repo.mkdir()
        cmd = docker_maven_command(repo, 17, ["verify", "--batch-mode"])
        assert cmd[0] == "docker"
        assert "run" in cmd
        assert f"{repo.resolve()}:/work" in cmd
        assert "freshbrew-maven:17" in cmd
        assert "verify" in cmd

    def test_docker_verify_command_is_shell_string(self, tmp_path: Path):
        repo = tmp_path / "repo"
        repo.mkdir()
        command = docker_verify_command(repo, 17)
        assert isinstance(command, str)
        assert "freshbrew-maven:17" in command
