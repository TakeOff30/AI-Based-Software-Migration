"""FreshBrew job result persistence fixes for agentic evaluation runs."""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from evaluation.freshbrew.constants import FRESHBREW_ROOT, PIPELINE_REPO_ROOT
from evaluation.freshbrew.pipeline_outcome import (
    extract_migration_outcome,
    short_agent_error,
    summarize_pipeline_outcome,
)

if TYPE_CHECKING:
    import multiprocessing

    from java_migration.eval.data_model import JobCfg, JobResult

logger = logging.getLogger(__name__)


def _safe_repo_name(repo_name: str) -> str:
    return repo_name.replace("/", "_")


def _clean_log_string(log_string: str) -> str:
    ansi_escape = re.compile(r"(?:\x1B[@-_][0-?]*[ -/]*[@-~])")
    return ansi_escape.sub("", log_string)


def result_yaml_is_valid(result_path: Path) -> bool:
    if not result_path.exists() or result_path.stat().st_size == 0:
        return False
    try:
        payload = yaml.safe_load(result_path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return False
    return isinstance(payload, dict) and "run_success" in payload


def save_job_results(job_cfg: JobCfg, job_result: JobResult, output_path: Path) -> None:
    """Persist per-repo artifacts; always writes a non-empty ``result.yaml``."""
    job_result_dir = output_path / _safe_repo_name(job_cfg.repo_name)
    job_result_dir.mkdir(parents=True, exist_ok=True)

    error_text = job_result.error
    if error_text:
        error_text = short_agent_error(
            error_text,
            stdout=job_result.migration_result.stdout if job_result.migration_result else "",
        )

    summary_dict: dict = {
        "run_success": job_result.run_success,
        "error": error_text,
    }

    if job_result.migration_result:
        build_result_dict = job_result.migration_result.build_result.model_dump()
        build_log = build_result_dict.pop("build_log")
        summary_dict["build_result"] = build_result_dict

        with open(job_result_dir / "build.log", "w", encoding="utf-8") as fout:
            fout.write(build_log)

        stdout_content = _clean_log_string(job_result.migration_result.stdout)
        with open(job_result_dir / "stdout.log", "w", encoding="utf-8") as fout:
            fout.write(stdout_content)

        pipeline_output = job_result.migration_result.output
        if pipeline_output:
            with open(job_result_dir / "pipeline_output.json", "w", encoding="utf-8") as fout:
                fout.write(pipeline_output)
            outcome = extract_migration_outcome(
                job_result.migration_result.stdout or pipeline_output
            )
            if outcome:
                summary_dict["pipeline_outcome"] = summarize_pipeline_outcome(outcome)

        with open(job_result_dir / "diff.patch", "w", newline="", encoding="utf-8") as fout:
            fout.write(job_result.migration_result.diff)
            if job_result.migration_result.diff and not job_result.migration_result.diff.endswith("\n"):
                fout.write("\n")
    if job_result.error:
        with open(job_result_dir / "stderr.log", "w", encoding="utf-8") as fout:
            fout.write(job_result.error)

    with open(job_result_dir / "result.yaml", "w", encoding="utf-8") as fout:
        yaml.dump(summary_dict, fout, sort_keys=False)


def worker_wrapper(
    worker,
    job_cfg: JobCfg,
    results_dir: Path,
    progress_queue: multiprocessing.Queue,
) -> JobResult:
    if str(FRESHBREW_ROOT) not in sys.path:
        sys.path.insert(0, str(FRESHBREW_ROOT))

    from java_migration.eval.data_model import JobResult, MigrationResult  # noqa: E402

    cur_result_dir = results_dir / _safe_repo_name(job_cfg.repo_name)
    result_path = cur_result_dir / "result.yaml"
    if result_yaml_is_valid(result_path):
        try:
            logger.info("Returning saved result for repo %s", job_cfg.repo_name)
            migration_result = MigrationResult.from_dir(cur_result_dir)
            progress_queue.put(1)
            return JobResult(run_success=True, migration_result=migration_result)
        except Exception as exc:
            logger.warning("Failed loading saved result for repo %s: %s", job_cfg.repo_name, exc)

    try:
        result = worker(job_cfg)
        save_job_results(job_cfg, result, results_dir)
    except Exception as exc:
        logger.exception(exc)
        result = JobResult(run_success=False, error=str(exc))
        save_job_results(job_cfg, result, results_dir)
    finally:
        progress_queue.put(1)

    return result


def _pool_initializer(pipeline_repo_root: str, timeout_seconds: int) -> None:
    """Re-apply FreshBrew patches in multiprocessing pool workers (spawn-safe)."""
    if str(FRESHBREW_ROOT) not in sys.path:
        sys.path.insert(0, str(FRESHBREW_ROOT))

    from evaluation.freshbrew.dockerized_maven import patch_maven_backend
    from evaluation.freshbrew.pipeline_agent import patch_worker_backend

    patch_maven_backend()
    patch_worker_backend(
        pipeline_repo_root=Path(pipeline_repo_root),
        timeout_seconds=timeout_seconds if timeout_seconds > 0 else None,
    )


class FreshbrewEvalRunner:
    """EvalRunner that persists timeout failures and uses fixed result persistence."""

    def __init__(self, *, concurrency: int = 8, timeout_seconds: int = 1800) -> None:
        self.concurrency = concurrency
        self.timeout_seconds = timeout_seconds

    def run(self, dataset_path: Path, agent_config_path: Path, **kwargs) -> Path:
        if str(FRESHBREW_ROOT) not in sys.path:
            sys.path.insert(0, str(FRESHBREW_ROOT))

        from java_migration.eval.eval_runner import EvalRunner  # noqa: E402

        runner = EvalRunner(concurrency=self.concurrency, timeout_seconds=self.timeout_seconds)
        runner._run_jobs = self._run_jobs  # type: ignore[method-assign]
        return runner.run(dataset_path, agent_config_path, **kwargs)

    def _run_jobs(self, job_cfgs: list[JobCfg], results_dir: Path) -> list[JobResult]:
        import multiprocessing
        import multiprocessing.context

        if str(FRESHBREW_ROOT) not in sys.path:
            sys.path.insert(0, str(FRESHBREW_ROOT))

        import java_migration.eval.eval_runner as eval_runner  # noqa: E402

        from java_migration.eval.data_model import JobResult  # noqa: E402
        from java_migration.eval.eval_runner import listener  # noqa: E402

        worker = eval_runner.Worker()
        manager = multiprocessing.Manager()
        progress_queue = manager.Queue()
        progress_process = multiprocessing.Process(target=listener, args=(progress_queue, len(job_cfgs)))
        progress_process.start()

        with multiprocessing.Pool(
            processes=self.concurrency,
            initializer=_pool_initializer,
            initargs=(str(PIPELINE_REPO_ROOT), self.timeout_seconds),
        ) as pool:
            task_futures = [
                pool.apply_async(worker_wrapper, (worker, job_cfg, results_dir, progress_queue))
                for job_cfg in job_cfgs
            ]
            job_results: list[JobResult] = []
            for task_future, job_cfg in zip(task_futures, job_cfgs, strict=True):
                try:
                    result = task_future.get(timeout=self.timeout_seconds)
                    job_results.append(result)
                except multiprocessing.context.TimeoutError:
                    progress_queue.put(1)
                    result = JobResult(
                        run_success=False,
                        error=f"Job timed out after {self.timeout_seconds} seconds",
                    )
                    save_job_results(job_cfg, result, results_dir)
                    job_results.append(result)

        progress_process.join()
        return job_results


def patch_result_persistence() -> None:
    import java_migration.eval.eval_runner as eval_runner

    eval_runner.save_job_results = save_job_results
    eval_runner.worker_wrapper = worker_wrapper
    eval_runner._output_exists = lambda path: result_yaml_is_valid(path / "result.yaml")
