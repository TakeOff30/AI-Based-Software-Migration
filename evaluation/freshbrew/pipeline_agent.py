"""FreshBrew Agent adapter that runs the agentic migration pipeline via subprocess."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from evaluation.freshbrew.constants import FRESHBREW_ROOT, PIPELINE_REPO_ROOT

if str(FRESHBREW_ROOT) not in sys.path:
    sys.path.insert(0, str(FRESHBREW_ROOT))

from java_migration.eval.agent import Agent  # noqa: E402
from java_migration.eval.data_model import JobCfg  # noqa: E402
from java_migration.eval.worker import Worker  # noqa: E402


def _pipeline_invoke_command(module: str, args: list[str]) -> list[str]:
    """Use pre-built venv Python in Docker; ``uv run`` on the host."""
    python_bin = os.environ.get("PIPELINE_PYTHON", "").strip()
    if python_bin:
        return [python_bin, "-m", module, *args]
    return ["uv", "run", "python", "-m", module, *args]


class PipelineAgent(Agent):
    """Invoke ``evaluation.freshbrew_pipeline_entry`` in the pipeline uv environment."""

    def __init__(
        self,
        repo_path: Path,
        target_jdk: int,
        *,
        pipeline_repo_root: Path = PIPELINE_REPO_ROOT,
        source_jdk: int | None = None,
        timeout_seconds: int | None = None,
    ) -> None:
        self.repo_path = repo_path.resolve()
        self.target_jdk = target_jdk
        self.pipeline_repo_root = pipeline_repo_root.resolve()
        self.source_jdk = source_jdk
        self.timeout_seconds = timeout_seconds

    def run(self, prompt: str) -> str:
        del prompt  # FreshBrew prompt is informational; pipeline uses synthetic SBOMDiff.
        args = [
            "--repo-path",
            str(self.repo_path),
            "--target-jdk",
            str(self.target_jdk),
        ]
        if self.source_jdk is not None:
            args.extend(["--source-jdk", str(self.source_jdk)])

        cmd = _pipeline_invoke_command("evaluation.freshbrew_pipeline_entry", args)

        proc = subprocess.run(
            cmd,
            cwd=str(self.pipeline_repo_root),
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(
                f"Pipeline subprocess failed (exit {proc.returncode}) for {self.repo_path}: {detail}"
            )
        return proc.stdout.strip() or json.dumps({"status": "unknown"})


class PipelineWorker(Worker):
    """FreshBrew worker that uses ``PipelineAgent`` for ``agent_type=agentic`` jobs."""

    pipeline_repo_root: Path = PIPELINE_REPO_ROOT
    pipeline_timeout_seconds: int | None = None

    def _get_agent(self, job: JobCfg) -> Agent:
        if job.agent_config.agent_type == "agentic":
            return PipelineAgent(
                job.workspace_dir,
                job.agent_config.target_jdk_version,
                pipeline_repo_root=self.pipeline_repo_root,
                timeout_seconds=self.pipeline_timeout_seconds,
            )
        return super()._get_agent(job)


def patch_worker_backend(*, pipeline_repo_root: Path = PIPELINE_REPO_ROOT) -> None:
    import java_migration.eval.eval_runner as eval_runner

    PipelineWorker.pipeline_repo_root = pipeline_repo_root.resolve()
    eval_runner.Worker = PipelineWorker
