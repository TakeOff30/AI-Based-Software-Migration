"""Build MigrationSpec for FreshBrew JDK migration tasks."""

from __future__ import annotations

import shutil
from pathlib import Path

from evaluation.freshbrew.constants import DEFAULT_SOURCE_JDK, SOURCE_MIRROR_DIRNAME
from evaluation.freshbrew.docker_utils import docker_verify_command
from evaluation.freshbrew.orchestrator_task_prompt import build_freshbrew_orchestrator_task_prompt
from evaluation.sbom_adapter import build_synthetic_sbom
from models import MigrationSpec, SBOMDiff


def build_jdk_sbom_diff(source_jdk: str, target_jdk: str) -> SBOMDiff:
    """Synthetic one-component diff representing a JDK runtime upgrade."""
    source_sbom = build_synthetic_sbom({"java-runtime": source_jdk})
    target_sbom = build_synthetic_sbom({"java-runtime": target_jdk})
    return SBOMDiff.compute(source_sbom=source_sbom, target_sbom=target_sbom)


def _copy_ignore(_dir: str, names: list[str]) -> set[str]:
    ignored = {SOURCE_MIRROR_DIRNAME, ".git"}
    return {name for name in names if name in ignored}


def ensure_source_mirror(repo_path: Path) -> Path:
    """
    Copy the pristine cloned repo to a sibling mirror so ``source_repo_path`` and
    ``target_repo_path`` differ (write guard requires distinct paths).
    """
    repo_path = repo_path.resolve()
    mirror = repo_path.parent / SOURCE_MIRROR_DIRNAME
    if mirror.exists():
        shutil.rmtree(mirror)
    shutil.copytree(repo_path, mirror, ignore=_copy_ignore)
    return mirror


def build_migration_spec(
    repo_path: Path,
    target_jdk: int | str,
    *,
    source_jdk: int | str = DEFAULT_SOURCE_JDK,
    python_version: str = "3.12",
    task_prompt: str | None = None,
) -> MigrationSpec:
    repo_path = repo_path.resolve()
    source_mirror = ensure_source_mirror(repo_path)
    sbom_diff = build_jdk_sbom_diff(str(source_jdk), str(target_jdk))
    test_command = docker_verify_command(repo_path, target_jdk, clean=False)
    if task_prompt is None:
        task_prompt = build_freshbrew_orchestrator_task_prompt(
            target_jdk,
            source_jdk=source_jdk,
        )

    return MigrationSpec(
        migration_type="version",
        sbom_diff=sbom_diff,
        source_repo_path=source_mirror,
        target_repo_path=repo_path,
        python_executable=None,
        test_command=test_command,
        python_version=python_version,
        task_prompt=task_prompt,
    )
