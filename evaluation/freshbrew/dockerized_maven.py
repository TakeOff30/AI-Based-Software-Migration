"""Run FreshBrew Maven commands inside per-JDK Docker images."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from evaluation.freshbrew.constants import FRESHBREW_ROOT
from evaluation.freshbrew.docker_utils import docker_maven_command

if str(FRESHBREW_ROOT) not in sys.path:
    sys.path.insert(0, str(FRESHBREW_ROOT))

from java_migration.maven.maven_runner import CliResult, Maven  # noqa: E402


class DockerizedMaven(Maven):
    """FreshBrew ``Maven`` backend that executes ``mvn`` inside ``freshbrew-maven:<jdk>``."""

    def _use_wrapper(self, repo_path: Path) -> bool:
        return (repo_path / "mvnw").exists() and (
            repo_path / ".mvn" / "wrapper" / "maven-wrapper.properties"
        ).exists()

    def _run_in_docker(self, repo_path: Path, mvn_args: list[str]) -> CliResult:
        use_wrapper = self._use_wrapper(repo_path)
        if use_wrapper:
            self._ensure_mvnw_executable(repo_path)

        cmd = docker_maven_command(
            repo_path,
            self.target_java_version,
            mvn_args,
            use_wrapper=use_wrapper,
        )
        result = subprocess.run(cmd, capture_output=True, cwd=str(repo_path))
        return CliResult(
            status=result.returncode,
            stdout=result.stdout.decode("utf-8"),
            stderr=result.stderr.decode("utf-8"),
        )

    def compile(self, repo_path: Path, clean: bool = False) -> CliResult:
        mvn_args = [
            "compile",
            "--batch-mode",
            "-Dorg.slf4j.simpleLogger.log.org.apache.maven.cli.transfer.Slf4jMavenTransferListener=warn",
            f"-Dmaven.compiler.source={self.target_java_version}",
            f"-Dmaven.compiler.target={self.target_java_version}",
        ]
        if clean:
            mvn_args.insert(0, "clean")
        return self._run_in_docker(repo_path, mvn_args)

    def test(self, repo_path: Path, skip_tests: bool = False, clean: bool = False) -> CliResult:
        mvn_args = [
            "verify",
            "--batch-mode",
            "-Dorg.slf4j.simpleLogger.log.org.apache.maven.cli.transfer.Slf4jMavenTransferListener=warn",
            f"-Dmaven.compiler.source={self.target_java_version}",
            f"-Dmaven.compiler.target={self.target_java_version}",
        ]
        if skip_tests:
            mvn_args.append("-DskipTests")
            mvn_args.append("-DskipITs")
        if clean:
            mvn_args.insert(0, "clean")
        return self._run_in_docker(repo_path, mvn_args)


def patch_maven_backend() -> None:
    """Replace ``Maven`` at FreshBrew lookup sites so verifiers use Docker."""
    import java_migration.eval.maven_build_verifier as maven_build_verifier

    maven_build_verifier.Maven = DockerizedMaven
