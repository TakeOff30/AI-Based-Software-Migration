"""FreshBrew Agent adapter that runs the agentic migration pipeline via subprocess."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from evaluation.freshbrew.constants import FRESHBREW_ROOT, PIPELINE_REPO_ROOT
from evaluation.freshbrew.pipeline_outcome import extract_migration_outcome, short_agent_error

if str(FRESHBREW_ROOT) not in sys.path:
    sys.path.insert(0, str(FRESHBREW_ROOT))

from java_migration.eval.agent import Agent  # noqa: E402
from java_migration.eval.data_model import JobCfg, JobResult, MigrationResult  # noqa: E402
from java_migration.eval.maven_build_verifier import MavenBuildVerifier  # noqa: E402
from java_migration.eval.utils import create_git_patch  # noqa: E402
from java_migration.eval.worker import Worker  # noqa: E402
from java_migration.repo_workspace import RepoWorkspace  # noqa: E402

logger = logging.getLogger(__name__)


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
        log_parts = [part for part in (proc.stdout, proc.stderr) if part]
        combined_log = "\n".join(log_parts).strip()
        if combined_log:
            print(combined_log, end="")

        outcome = extract_migration_outcome(proc.stdout or "")
        if outcome is not None:
            return json.dumps(outcome)

        if proc.returncode != 0:
            detail = combined_log or f"exit code {proc.returncode}"
            raise RuntimeError(
                f"Pipeline subprocess failed (exit {proc.returncode}) for {self.repo_path}: {detail}"
            )
        return proc.stdout.strip() or json.dumps({"status": "unknown"})


class PipelineWorker(Worker):
    """FreshBrew worker that uses ``PipelineAgent`` and always captures verify + diff."""

    pipeline_repo_root: Path = PIPELINE_REPO_ROOT
    pipeline_timeout_seconds: int | None = None

    def __call__(self, job: JobCfg) -> JobResult:
        repo_workspace = None
        buffer = io.StringIO()
        agent_error: str | None = None
        agent_output = ""
        try:
            logger.info("Processing job %s", job)
            repo_workspace = RepoWorkspace.from_git(job.repo_name, job.workspace_dir, job.commit)
            agent = self._get_agent(job)

            logger.info("Running agent")
            with contextlib.redirect_stdout(buffer):
                agent_output = agent.run(job.agent_config.prompt)
        except Exception as exc:
            logger.exception(exc)
            agent_error = short_agent_error(str(exc), stdout=buffer.getvalue())

        stdout = buffer.getvalue()
        try:
            logger.info("Verifying build")
            start_time = time.perf_counter()
            build_result = MavenBuildVerifier().verify(
                repo_path=job.workspace_dir,
                target_java_version=str(job.agent_config.target_jdk_version),
                clean=True,
            )
            build_result.build_time = time.perf_counter() - start_time
            repo_diff = create_git_patch(job.workspace_dir)
            migration_result = MigrationResult(
                build_result=build_result,
                output=agent_output,
                stdout=stdout,
                diff=repo_diff,
            )
            return JobResult(
                run_success=agent_error is None,
                error=agent_error,
                migration_result=migration_result,
            )
        except Exception as exc:
            logger.exception(exc)
            verify_error = short_agent_error(str(exc), stdout=stdout)
            combined_error = agent_error or verify_error
            if agent_error and verify_error and verify_error not in agent_error:
                combined_error = f"{agent_error}; verify failed: {verify_error}"
            return JobResult(run_success=False, error=combined_error)
        finally:
            if repo_workspace:
                repo_workspace.clean()

    def _get_agent(self, job: JobCfg) -> Agent:
        if job.agent_config.agent_type == "agentic":
            return PipelineAgent(
                job.workspace_dir,
                job.agent_config.target_jdk_version,
                pipeline_repo_root=self.pipeline_repo_root,
                timeout_seconds=self.pipeline_timeout_seconds,
            )
        return super()._get_agent(job)


def patch_worker_backend(
    *,
    pipeline_repo_root: Path = PIPELINE_REPO_ROOT,
    timeout_seconds: int | None = None,
) -> None:
    import java_migration.eval.eval_runner as eval_runner
    import java_migration.eval.worker as worker_module

    PipelineWorker.pipeline_repo_root = pipeline_repo_root.resolve()
    PipelineWorker.pipeline_timeout_seconds = timeout_seconds
    worker_module.Worker = PipelineWorker
    eval_runner.Worker = PipelineWorker
