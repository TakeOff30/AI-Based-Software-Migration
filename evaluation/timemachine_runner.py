import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

_CURRENT_UID_GID = f"{os.getuid()}:{os.getgid()}"

from evaluation import task_loader, sbom_adapter
from evaluation.metrics import save_metrics
from evaluation.results_jsonl import load_completed_repo_names
from models import MigrationSpec
from evaluation.pipeline_subprocess import (
    TaskTimeout,
    run_in_subprocess,
    run_pipeline_payload,
    task_timeout_seconds,
)
from evaluation.quota import daily_quota_reset_epoch, is_credit_exhausted
from tools.execution import clear_test_caches
from models import MigrationOutcome, PipelineOutcome
from utils.llm_config import load_llm_settings

TASKS_JSONL = Path(__file__).parent / "data" / "timemachine-bench-verified.jsonl"
WORKSPACE_DIR = Path("workspace/repos")
#: Override so two benchmark variants can run side by side without sharing clones.
WORKSPACE_DIR_ENV = "BENCH_WORKSPACE_DIR"
#: Label for this run: names the Docker tags and the results file, so two
#: configurations (say a prompt ablation) can run at once without colliding.
VARIANT_ENV = "BENCH_VARIANT"
DEFAULT_VARIANT = "orchestrator"
RESULTS_DIR = Path("evaluation/results")

DEFAULT_PYTHON_VERSION = "3.12"

def _workspace_dir() -> Path:
    return Path(os.environ.get(WORKSPACE_DIR_ENV) or WORKSPACE_DIR)


def _variant() -> str:
    return (os.environ.get(VARIANT_ENV) or "").strip() or DEFAULT_VARIANT


def _image_tag(task: dict, variant: str) -> str:
    """Docker tag per repo *and* variant, so parallel runs never remove each other's image."""
    escaped = task["repo_name"].replace("/", "__")
    return f"timemachine_{escaped}_{variant}".lower()


def _host_bind_mount_path(repo_under_workspace: Path) -> Path:
    """Host path for ``docker run -v``. Daemon resolves binds on the host; Compose maps ``./workspace`` ↔ ``/app/workspace``."""
    resolved = repo_under_workspace.resolve()
    host_root = os.environ.get("HOST_PROJECT_ROOT", "").strip()
    if not host_root:
        return resolved
    workspace = _workspace_dir()
    ctr_repos = Path(os.environ.get("PIPELINE_PROJECT_ROOT", "/app")).resolve() / workspace
    rel = resolved.relative_to(ctr_repos)
    return (Path(host_root).resolve() / workspace / rel).resolve()


def _commit_baseline(target_path: Path) -> None:
    """Snapshot the benchmark-patched state so the agent's changes can be diffed cleanly."""
    subprocess.run(["git", "add", "-A"], cwd=target_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=benchmark@local", "-c", "user.name=benchmark",
         "-c", "commit.gpgsign=false",
         "commit", "--allow-empty", "-m", "benchmark-patch baseline"],
        cwd=target_path, check=True, capture_output=True,
    )


def _parse_workdir(dockerfile_text: str) -> str:
    """Return the last WORKDIR declared in the Dockerfile, defaulting to /app."""
    matches = re.findall(r"^\s*WORKDIR\s+(\S+)", dockerfile_text, re.MULTILINE | re.IGNORECASE)
    return matches[-1] if matches else "/app"


def _build_docker_image(task: dict, target_path: Path, variant: str) -> tuple[str, str]:
    """Build the task's Docker image with dependencies installed. Returns (image_tag, workdir)."""
    escaped = task["repo_name"].replace("/", "__")
    image_tag = _image_tag(task, variant)
    workdir = _parse_workdir(task["dockerfile"])

    with tempfile.TemporaryDirectory() as tmp:
        dockerfile_path = task_loader.build_task_dockerfile(task, Path(tmp))
        container_context = target_path.parent.resolve()
        container_repo_copy = container_context / escaped

        if not container_context.is_dir():
            raise FileNotFoundError(
                f"Docker build context (workspace path) is not a directory: {container_context}"
            )
        if not container_repo_copy.is_dir():
            raise FileNotFoundError(
                f"Expected repo directory {container_repo_copy} for Dockerfile COPY {escaped!r} "
                f"(under context {container_context})."
            )

        proc = subprocess.run(
            ["docker", "build", "--network=host",
             "-f", str(dockerfile_path),
             "-t", image_tag,
             str(container_context)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            merged = (
                "\n".join(
                    ("--- docker build stdout ---", proc.stdout.strip(), "--- docker build stderr ---", proc.stderr.strip())
                ).strip()
            )
            raise RuntimeError(
                f"Docker build exited {proc.returncode} for {image_tag} "
                f"(container_context={container_context}).\n{merged}"
            )

    return image_tag, workdir


#: Same per-run limit as the single-agent baseline's test container.
VERIFICATION_TIMEOUT_SECONDS = 600


def _run_docker_verification(image_tag: str, target_path: Path, workdir: str) -> tuple[bool, str]:
    """Run the test suite by mounting the agent-modified source into the pre-built image.

    A suite that hangs fails after ``VERIFICATION_TIMEOUT_SECONDS``; the container is removed by
    name, since stopping the docker client leaves it running (one hung for 12 hours).
    """
    name = f"verify-{uuid.uuid4().hex[:12]}"
    try:
        result = subprocess.run(
            ["docker", "run", "--rm", "--name", name,
             "-v", f"{_host_bind_mount_path(target_path)}:{workdir}", image_tag],
            capture_output=True, text=True, timeout=VERIFICATION_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
        partial = exc.output.decode() if isinstance(exc.output, bytes) else (exc.output or "")
        return False, f"{partial}\nVerification timed out after {VERIFICATION_TIMEOUT_SECONDS}s."
    return result.returncode == 0, result.stdout + result.stderr


_CHOWN_TIMEOUT_SECONDS = 300


def _chown_clone_to_current_user(image_tag: str, target_path: Path, workdir: str) -> bool:
    """Give the clone back to the current user after the root test container wrote into it.

    Tests run as root, like the benchmark harness, because the images are built as root and
    some test scripts write caches or virtualenvs. The task image itself performs the chown:
    it is already local and has coreutils. Never raises; a failure is reported and returns False.
    """
    try:
        result = subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "chown",
             "-v", f"{_host_bind_mount_path(target_path)}:{workdir}", image_tag,
             "-R", _CURRENT_UID_GID, workdir],
            capture_output=True, text=True, timeout=_CHOWN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        print(f"  WARNING: chown of {target_path} timed out after {_CHOWN_TIMEOUT_SECONDS}s")
        return False
    if result.returncode != 0:
        print(f"  WARNING: chown of {target_path} exited {result.returncode}: {result.stderr.strip()}")
        return False
    return True


def _capture_agent_diff(target_path: Path) -> str:
    """Return a unified diff of only the .py non-test files the agent changed."""
    result = subprocess.run(
        ["git", "diff", "HEAD", "--",
         "*.py", ":(exclude)**/test_*.py", ":(exclude)**/*_test.py"],
        cwd=target_path, capture_output=True, text=True,
    )
    return result.stdout


def _build_migration_spec(task: dict, source_path: Path, target_path: Path,
                          image_tag: str, workdir: str, *, agent_migrates_tests: bool = False) -> MigrationSpec:
    mount_source = _host_bind_mount_path(target_path)
    test_command = (
        f"docker run --rm "
        f"-v {mount_source}:{workdir} "
        f"{image_tag}"
    )
    return MigrationSpec(
        migration_type="version",
        sbom_diff=sbom_adapter.build_sbom_diff_from_task(
            task, benchmark_repo_root=target_path
        ),
        source_repo_path=source_path.resolve(),
        target_repo_path=target_path.resolve(),
        test_command=test_command,
        python_version=DEFAULT_PYTHON_VERSION,
        test_edit_policy="harness_only" if agent_migrates_tests else "forbid",
    )


def _relative_occurrences(manifest, target_path: Path) -> list[dict]:
    """Occurrence locations keyed the way gold patches are: repo-relative paths."""
    if manifest is None:
        return []
    root = target_path.resolve()
    rows = []
    for occurrence in manifest.occurrences:
        path = Path(occurrence.file_path)
        try:
            file = str(path.resolve().relative_to(root))
        except ValueError:
            file = occurrence.file_path
        rows.append(
            {
                "file": file,
                "api_path": occurrence.api_path,
                "api_status": occurrence.api_status,
                "line_start": occurrence.line_start,
                "line_end": occurrence.line_end,
                "package": occurrence.package_name,
                "api_call": occurrence.api_call,
                "signature_change": occurrence.signature_change,
            }
        )
    return rows


#: Margin after the advertised reset before the first request goes out.
_QUOTA_RESET_MARGIN_SECONDS = 120


def _wait_for_daily_quota(reset_epoch: float, *, now=time.time, sleep=time.sleep) -> None:
    """Block until OpenRouter's daily free-tier quota is back; the task is then retried."""
    delay = max(0.0, reset_epoch - now()) + _QUOTA_RESET_MARGIN_SECONDS
    resume_at = datetime.fromtimestamp(now() + delay).strftime("%Y-%m-%d %H:%M:%S")
    # Flushed: with stdout redirected to a file, a buffered line would leave the log silent for hours.
    print(f"  Daily free-tier quota exhausted; waiting {delay / 60:.0f} min (until {resume_at}).", flush=True)
    sleep(delay)


def _cleanup_task_worktrees(source_path: Path | None, target_path: Path | None) -> None:
    """Remove cloned repos after each task once the JSONL line is flushed."""
    for path in (source_path, target_path):
        if path is None:
            continue
        try:
            if path.exists():
                shutil.rmtree(path)
        except OSError as exc:
            print(f"  WARN: could not remove {path}: {exc}")


def select_tasks(tasks: list[dict], *, agent_migrates_tests: bool) -> list[dict]:
    """In agent-migrates-tests mode only tasks whose test suite needs migrating are run."""
    if not agent_migrates_tests:
        return tasks
    return [task for task in tasks if (task.get("test_patch") or "").strip()]


def run_benchmark(
    limit: int | None = None,
    results_jsonl: Path | None = None,
    tasks_jsonl: Path = TASKS_JSONL,
    *,
    agent_migrates_tests: bool = False,
) -> None:
    """Run the tasks; with ``agent_migrates_tests`` the benchmark's ``test_patch`` is left out and the
    migrator migrates the test harness itself under ``test_edit_policy = "harness_only"``."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    # Validate the LLM settings once here; otherwise a bad MODEL, key or routing
    # would surface inside every task's child process as a campaign of error rows.
    model = load_llm_settings().model
    variant = _variant()
    workspace_dir = _workspace_dir()
    model_tag = model.replace("/", "_")
    if results_jsonl is None:
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        results_path = RESULTS_DIR / f"run_{run_id}_{model_tag}_{variant}.jsonl"
    else:
        results_path = results_jsonl.expanduser().resolve()
        results_path.parent.mkdir(parents=True, exist_ok=True)

    tasks = select_tasks(task_loader.load_tasks(tasks_jsonl), agent_migrates_tests=agent_migrates_tests)[:limit]
    completed = load_completed_repo_names(results_path)
    print(f"Results file: {results_path}")
    print(f"Pipeline: deep-agents orchestrator ({variant}); workspace: {workspace_dir}")
    print(f"Loaded {len(tasks)} tasks — {len(completed)} already completed")

    with results_path.open("a") as results_file:
        for task in tasks:
            repo_name = task["repo_name"]

            if repo_name in completed:
                print(f"[SKIP] {repo_name}")
                continue

            print(f"[RUN] {repo_name}")
            try:
                result = _run_task(task, model, variant, workspace_dir, agent_migrates_tests)
            except CreditsExhausted:
                # No row is written, so rerunning the same command resumes at this task.
                print(f"CREDITS EXHAUSTED at {repo_name}, stopping")
                raise SystemExit(3)
            results_file.write(json.dumps(result) + "\n")
            results_file.flush()
            completed.add(repo_name)
            print(
                "  -> "
                f"migration_succeeded={result['migration_succeeded']} "
                f"infra_ok={result['infra_ok']}"
            )

    metrics_path = results_path.with_suffix(".metrics.json")
    save_metrics(results_path, metrics_path)
    print(f"\nMetrics saved to {metrics_path}")


class CreditsExhausted(RuntimeError):
    """The provider balance ran out; the task is not a model failure and must be rerun."""


def _run_task(task: dict, model: str, variant: str,
              workspace_dir: Path, agent_migrates_tests: bool = False) -> dict:
    """Run one task to a result row, waiting out a daily quota exhaustion instead of recording it."""
    while True:
        result = _attempt_task(task, model, variant, workspace_dir, agent_migrates_tests)
        if is_credit_exhausted(f"{result.get('error') or ''} {result.get('abort_reason') or ''}"):
            raise CreditsExhausted(task["repo_name"])
        reset_epoch = daily_quota_reset_epoch(result.get("error") or "")
        if reset_epoch is None:
            return result
        _wait_for_daily_quota(reset_epoch)


def _apply_outcome_to_result(result: dict, outcome: MigrationOutcome | None) -> None:
    """Map the orchestrator's ``MigrationOutcome`` onto the JSONL row (metrics keys unchanged)."""
    result["migration_succeeded"] = outcome is not None and outcome.status == "success"
    if outcome is None:
        result["pipeline_status"] = None
        return
    result["pipeline_status"] = outcome.status
    result["abort_reason"] = outcome.abort_reason
    result["pipeline_llm_calls"] = outcome.llm_calls
    result["pipeline_input_tokens"] = outcome.input_tokens
    result["pipeline_output_tokens"] = outcome.output_tokens
    result["pipeline_fixer_iterations"] = outcome.fixer_iterations
    result["pipeline_reviewer_rounds"] = outcome.reviewer_rounds
    result["pipeline_wave"] = outcome.wave
    result["pipeline_budget_exceeded"] = outcome.budget_exceeded
    if outcome.test_summary:
        result["pipeline_test_summary"] = outcome.test_summary


def _attempt_task(task: dict, model: str, variant: str,
                  workspace_dir: Path, agent_migrates_tests: bool = False) -> dict:
    repo_name = task["repo_name"]
    result = {
        "repo_name": repo_name,
        "model": model,
        "pipeline": "orchestrator",
        "variant": variant,
        "difficulty": task.get("difficulty"),
        "related_modules": task.get("related_modules"),
        "agent_migrates_tests": agent_migrates_tests,
        "migration_succeeded": False,
        "infra_ok": False,
        "timed_out": False,
        "error": None,
    }

    image_tag: str | None = None
    workdir: str | None = None
    source_path: Path | None = None
    target_path: Path | None = None
    try:
        source_path, target_path = task_loader.prepare_task_repo(
            task, workspace_dir, apply_test_patch=not agent_migrates_tests
        )
        _commit_baseline(target_path)
        image_tag, workdir = _build_docker_image(task, target_path, variant)
        spec = _build_migration_spec(
            task, source_path, target_path, image_tag, workdir, agent_migrates_tests=agent_migrates_tests
        )
        # One task per child process, so a hung LLM call cannot stall the campaign.
        outcome = PipelineOutcome.model_validate(
            run_in_subprocess(
                run_pipeline_payload,
                spec.model_dump(mode="json"),
                timeout_seconds=task_timeout_seconds(),
            )
        )
        # The pipeline's root test runs left root-owned caches that clear_test_caches must remove.
        _chown_clone_to_current_user(image_tag, target_path, workdir)
        pipeline_succeeded = outcome.succeeded
        _apply_outcome_to_result(result, outcome.outcome)
        result["duration_seconds"] = round(outcome.duration_seconds, 1)
        result["pipeline_iterations"] = outcome.iterations
        result["pipeline_remaining_removed"] = outcome.remaining_removed
        result["pipeline_test_edit_policy"] = outcome.test_edit_policy
        result["pipeline_test_edit_summary"] = outcome.test_edit_summary
        result["pipeline_test_edits"] = [record.model_dump(mode="json") for record in outcome.test_edits]
        manifest = outcome.occurrence_manifest
        result["occurrence_count"] = len(manifest.occurrences) if manifest else 0
        result["search_summary"] = manifest.search_summary if manifest else None
        result["occurrences"] = _relative_occurrences(manifest, target_path)
        result["test_files"] = task.get("test_files")
        if pipeline_succeeded:
            # Fresh-container semantics: no last-failed cache from the pipeline's runs.
            clear_test_caches(target_path)
            passed, verification_output = _run_docker_verification(
                image_tag, target_path, workdir
            )
            result["docker_recheck_passed"] = passed
            result["docker_verification_output"] = verification_output
        else:
            result["docker_recheck_passed"] = None
        result["infra_ok"] = True
        result["agent_diff"] = _capture_agent_diff(target_path)
        result["gold_patch"] = task.get("gold_patch", "")
    except TaskTimeout as e:
        # The killed child returns no outcome, so budget and token fields stay unset.
        result["timed_out"] = True
        result["duration_seconds"] = task_timeout_seconds()
        result["error"] = str(e)
        print(f"  TIMEOUT: {e}")
    except Exception as e:
        result["error"] = str(e)
        result["infra_ok"] = False
        print(f"  ERROR: {e}")
    finally:
        if image_tag:
            _chown_clone_to_current_user(image_tag, target_path, workdir)
            subprocess.run(["docker", "rmi", "-f", image_tag], capture_output=True)
        _cleanup_task_worktrees(source_path, target_path)
    return result


if __name__ == "__main__":
    import argparse

    # Loaded here rather than at import time so `.env` does not leak into test runs.
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Max number of tasks to run")
    parser.add_argument(
        "--results-jsonl",
        type=Path,
        default=None,
        help=(
            "Append to this JSONL and skip repo_name rows already present (resume). "
            "Default: new evaluation/results/run_<timestamp>_<model>_<variant>.jsonl"
        ),
    )
    parser.add_argument(
        "--tasks-jsonl",
        type=Path,
        default=TASKS_JSONL,
        help="Task file to run (default: the 100 verified TimeMachine-Bench tasks)",
    )
    parser.add_argument(
        "--agent-migrates-tests",
        action="store_true",
        help=(
            "Run only tasks with a test_patch, leave it unapplied and let the migrator migrate the "
            "test harness under test_edit_policy=harness_only (oracle-checked)."
        ),
    )
    args = parser.parse_args()
    run_benchmark(
        limit=args.limit,
        results_jsonl=args.results_jsonl,
        tasks_jsonl=args.tasks_jsonl,
        agent_migrates_tests=args.agent_migrates_tests,
    )
