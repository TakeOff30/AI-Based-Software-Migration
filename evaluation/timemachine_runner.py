import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

_CURRENT_UID_GID = f"{os.getuid()}:{os.getgid()}"

from evaluation import task_loader, sbom_adapter
from evaluation.metrics import save_metrics
from evaluation.results_jsonl import load_completed_repo_names
from models import MigrationOutcome, MigrationSpec
from main import run_pipeline

TASKS_JSONL = Path(__file__).parent / "data" / "timemachine-bench-verified.jsonl"
WORKSPACE_DIR = Path("workspace/repos")
RESULTS_DIR = Path("evaluation/results")

DEFAULT_PYTHON_VERSION = "3.12"

_POETRY_MIRROR_MARKER = "[[tool.poetry.source]]"
_POETRY_LOCK_RUN = (
    "RUN pip install poetry && rm -f poetry.lock && poetry lock --no-interaction"
)


def _prepare_task_dockerfile_text(dockerfile_text: str) -> str:
    """Insert ``poetry lock`` after mirror source injection for Poetry-based tasks."""
    if _POETRY_MIRROR_MARKER not in dockerfile_text:
        return dockerfile_text
    if _POETRY_LOCK_RUN in dockerfile_text:
        return dockerfile_text

    out: list[str] = []
    for line in dockerfile_text.splitlines():
        out.append(line)
        if _POETRY_MIRROR_MARKER in line and line.strip().upper().startswith("RUN"):
            out.append(_POETRY_LOCK_RUN)
    trailing_newline = dockerfile_text.endswith("\n")
    text = "\n".join(out)
    return f"{text}\n" if trailing_newline else text


def _host_bind_mount_path(repo_under_workspace: Path) -> Path:
    """Host path for ``docker run -v``. Daemon resolves binds on the host; Compose maps ``./workspace`` ↔ ``/app/workspace``."""
    resolved = repo_under_workspace.resolve()
    host_root = os.environ.get("HOST_PROJECT_ROOT", "").strip()
    if not host_root:
        return resolved
    ctr_repos = Path(os.environ.get("PIPELINE_PROJECT_ROOT", "/app")).resolve() / WORKSPACE_DIR
    rel = resolved.relative_to(ctr_repos)
    return (Path(host_root).resolve() / WORKSPACE_DIR / rel).resolve()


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


def _build_docker_image(task: dict, target_path: Path) -> tuple[str, str]:
    """Build the task's Docker image with dependencies installed. Returns (image_tag, workdir)."""
    escaped = task["repo_name"].replace("/", "__")
    image_tag = f"timemachine_{escaped}".lower()
    workdir = _parse_workdir(task["dockerfile"])

    with tempfile.TemporaryDirectory() as tmp:
        dockerfile_path = Path(tmp) / f"{escaped}.Dockerfile"
        dockerfile_path.write_text(_prepare_task_dockerfile_text(task["dockerfile"]))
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


def _run_docker_verification(image_tag: str, target_path: Path, workdir: str) -> tuple[bool, str]:
    """Run the test suite by mounting the agent-modified source into the pre-built image."""
    result = subprocess.run(
        ["docker", "run", "--rm", "--user", _CURRENT_UID_GID,
         "-v", f"{_host_bind_mount_path(target_path)}:{workdir}", image_tag],
        capture_output=True, text=True,
    )
    return result.returncode == 0, result.stdout + result.stderr


def _capture_agent_diff(target_path: Path) -> str:
    """Return a unified diff of only the .py non-test files the agent changed."""
    result = subprocess.run(
        ["git", "diff", "HEAD", "--",
         "*.py", ":(exclude)**/test_*.py", ":(exclude)**/*_test.py"],
        cwd=target_path, capture_output=True, text=True,
    )
    return result.stdout


def _build_migration_spec(task: dict, source_path: Path, target_path: Path,
                          image_tag: str, workdir: str) -> MigrationSpec:
    mount_source = _host_bind_mount_path(target_path)
    test_command = (
        f"docker run --rm --user {_CURRENT_UID_GID} "
        f"-v {mount_source}:{workdir} "
        f"{image_tag}"
    )
    return MigrationSpec(
        migration_type="version",
        sbom_diff=sbom_adapter.build_sbom_diff_from_task(
            task, benchmark_repo_root=target_path
        ),
        source_repo_path=source_path,
        target_repo_path=target_path,
        test_command=test_command,
        python_version=DEFAULT_PYTHON_VERSION,
    )


def _apply_outcome_to_result(result: dict, outcome: MigrationOutcome | None) -> None:
    """Map ``MigrationOutcome`` onto the JSONL row (metrics keys unchanged)."""
    pipeline_succeeded = outcome is not None and outcome.status == "success"
    result["migration_succeeded"] = pipeline_succeeded
    result["passed"] = pipeline_succeeded
    if outcome is None:
        result["pipeline_status"] = None
        return
    result["pipeline_status"] = outcome.status
    result["abort_reason"] = outcome.abort_reason
    result["pipeline_llm_calls"] = outcome.llm_calls
    result["pipeline_fixer_iterations"] = outcome.fixer_iterations
    result["pipeline_reviewer_rounds"] = outcome.reviewer_rounds
    result["pipeline_wave"] = outcome.wave
    result["pipeline_budget_exceeded"] = outcome.budget_exceeded
    result["pipeline_llm_calls_limit"] = outcome.llm_calls_limit
    result["pipeline_fixer_iterations_limit"] = outcome.fixer_iterations_limit
    if outcome.test_summary:
        result["pipeline_test_summary"] = outcome.test_summary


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


def run_benchmark(limit: int | None = None, results_jsonl: Path | None = None) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    model = os.getenv("MODEL", "unknown")
    model_tag = model.replace("/", "_")
    if results_jsonl is None:
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        results_path = RESULTS_DIR / f"run_{run_id}_{model_tag}.jsonl"
    else:
        results_path = results_jsonl.expanduser().resolve()
        results_path.parent.mkdir(parents=True, exist_ok=True)

    tasks = task_loader.load_tasks(TASKS_JSONL, limit=limit)
    completed = load_completed_repo_names(results_path)
    print(f"Results file: {results_path}")
    print(f"Loaded {len(tasks)} tasks — {len(completed)} already completed")

    with results_path.open("a") as results_file:
        for task in tasks:
            repo_name = task["repo_name"]

            if repo_name in completed:
                print(f"[SKIP] {repo_name}")
                continue

            print(f"[RUN] {repo_name}")
            result = {
                "repo_name": repo_name,
                "model": model,
                "difficulty": task.get("difficulty"),
                "related_modules": task.get("related_modules"),
                "migration_succeeded": False,
                "infra_ok": False,
                "error": None,
            }

            image_tag: str | None = None
            source_path: Path | None = None
            target_path: Path | None = None
            try:
                source_path, target_path = task_loader.prepare_task_repo(task, WORKSPACE_DIR)
                _commit_baseline(target_path)
                image_tag, workdir = _build_docker_image(task, target_path)
                spec = _build_migration_spec(task, source_path, target_path, image_tag, workdir)
                outcome = run_pipeline(spec)
                _apply_outcome_to_result(result, outcome)
                if result["migration_succeeded"]:
                    if outcome.tests_passed:
                        result["docker_recheck_passed"] = True
                        result["docker_verification_output"] = outcome.test_summary or ""
                    else:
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
            except Exception as e:
                result["error"] = str(e)
                result["infra_ok"] = False
                print(f"  ERROR: {e}")
            finally:
                if image_tag:
                    subprocess.run(["docker", "rmi", "-f", image_tag], capture_output=True)

            results_file.write(json.dumps(result) + "\n")
            results_file.flush()
            completed.add(repo_name)
            _cleanup_task_worktrees(source_path, target_path)
            print(
                "  -> "
                f"migration_succeeded={result['migration_succeeded']} "
                f"infra_ok={result['infra_ok']}"
            )

    metrics_path = results_path.with_suffix(".metrics.json")
    save_metrics(results_path, metrics_path)
    print(f"\nMetrics saved to {metrics_path}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Max number of tasks to run")
    parser.add_argument(
        "--results-jsonl",
        type=Path,
        default=None,
        help=(
            "Append to this JSONL and skip repo_name rows already present (resume). "
            "Default: new evaluation/results/run_<timestamp>_<model>.jsonl"
        ),
    )
    args = parser.parse_args()
    run_benchmark(limit=args.limit, results_jsonl=args.results_jsonl)
