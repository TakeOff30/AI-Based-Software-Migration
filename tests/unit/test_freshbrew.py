"""Unit tests for FreshBrew evaluation integration."""

from pathlib import Path

import pytest

from evaluation.freshbrew.constants import SOURCE_MIRROR_DIRNAME
from evaluation.freshbrew.docker_utils import (
    docker_maven_command,
    docker_verify_command,
    host_bind_mount_path,
    image_tag,
)
from evaluation.freshbrew_adapter import build_jdk_sbom_diff, build_migration_spec, ensure_source_mirror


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
