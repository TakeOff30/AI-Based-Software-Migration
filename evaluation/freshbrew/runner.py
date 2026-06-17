"""Apply FreshBrew integration patches and run EvalRunner."""

from __future__ import annotations

import sys
from pathlib import Path

from evaluation.freshbrew.constants import FRESHBREW_ROOT, PIPELINE_REPO_ROOT
from evaluation.freshbrew.dockerized_maven import patch_maven_backend
from evaluation.freshbrew.env_validator import DockerEnvironmentValidator
from evaluation.freshbrew.pipeline_agent import patch_worker_backend
from evaluation.freshbrew.result_persistence import FreshbrewEvalRunner, patch_result_persistence

if str(FRESHBREW_ROOT) not in sys.path:
    sys.path.insert(0, str(FRESHBREW_ROOT))


def apply_freshbrew_patches(
    *,
    pipeline_repo_root=PIPELINE_REPO_ROOT,
    timeout_seconds: int | None = None,
) -> None:
    patch_maven_backend()
    patch_worker_backend(pipeline_repo_root=pipeline_repo_root, timeout_seconds=timeout_seconds)
    patch_result_persistence()


def run_freshbrew_evaluation(
    dataset_path,
    agent_config_path,
    *,
    target_jdk_version: int,
    concurrency: int = 1,
    timeout_seconds: int = 1800,
    max_examples: int = -1,
    experiment_root_dir=None,
    experiment_name: str | None = None,
    pipeline_repo_root=PIPELINE_REPO_ROOT,
) -> Path:
    apply_freshbrew_patches(
        pipeline_repo_root=pipeline_repo_root,
        timeout_seconds=timeout_seconds,
    )

    validator = DockerEnvironmentValidator()
    if not validator.validate(target_jdk_version):
        raise RuntimeError("FreshBrew Docker environment validation failed")

    runner = FreshbrewEvalRunner(concurrency=concurrency, timeout_seconds=timeout_seconds)
    kwargs = {}
    if experiment_root_dir is not None:
        kwargs["experiment_root_dir"] = experiment_root_dir
    if experiment_name is not None:
        kwargs["experiment_name"] = experiment_name

    return runner.run(
        dataset_path,
        agent_config_path,
        max_examples=max_examples,
        **kwargs,
    )
