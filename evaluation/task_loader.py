import json
import subprocess
import shutil
import tempfile
import os
from pathlib import Path


def load_tasks(jsonl_path: Path, limit: int | None = None) -> list[dict]:
    tasks = []
    with open(jsonl_path) as f:
        for line in f:
            line = line.strip()
            if line:
                tasks.append(json.loads(line))
                if limit is not None and len(tasks) >= limit:
                    break
    return tasks


def prepare_task_repo(task: dict, workspace_dir: Path, *, apply_test_patch: bool = True) -> tuple[Path, Path]:
    escaped = task["repo_name"].replace("/", "__")

    source_path = workspace_dir / "source" / escaped
    target_path = workspace_dir / "target" / escaped

    _clone_at_commit(task["repo_url"], task["commit_hash"], source_path)

    if target_path.exists():
        shutil.rmtree(target_path)
    shutil.copytree(source_path, target_path)

    # Upstream (`03_apply_patches.sh`) applies both before the agent runs: the
    # setup patch unpins dependencies, the test patch updates the suite to the new
    # API. Without the second one a correct migration still fails its own tests,
    # unless the migrator is asked to migrate the test harness itself.
    _apply_patch(task["patch"], target_path)
    if apply_test_patch:
        _apply_patch(task.get("test_patch") or "", target_path)

    return source_path, target_path


#: Tasks whose image injects a Poetry mirror source must re-lock, or the build
#: resolves against the wrong index.
_POETRY_MIRROR_MARKER = "[[tool.poetry.source]]"
_POETRY_LOCK_RUN = (
    "RUN pip install poetry && rm -f poetry.lock && poetry lock --no-interaction"
)


def prepare_task_dockerfile_text(dockerfile_text: str) -> str:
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
    text = "\n".join(out)
    return f"{text}\n" if dockerfile_text.endswith("\n") else text


def build_task_dockerfile(task: dict, tmp_dir: Path) -> Path:
    escaped = task["repo_name"].replace("/", "__")
    dockerfile_path = tmp_dir / f"{escaped}.Dockerfile"
    dockerfile_path.write_text(prepare_task_dockerfile_text(task["dockerfile"]))
    return dockerfile_path


def _clone_at_commit(repo_url: str, commit_hash: str, dest: Path) -> None:
    if dest.exists():
        return  # skip re-clone for resume support
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", repo_url, str(dest)], check=True)
    subprocess.run(["git", "checkout", commit_hash], cwd=dest, check=True)


def _apply_patch(patch: str, repo_dir: Path) -> None:
    """Apply a benchmark patch. Paths are literal (`-p0`), as in the upstream harness."""
    if not patch.strip():
        return
    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as f:
        f.write(patch)
        patch_file = f.name
    try:
        subprocess.run(["git", "apply", "-p0", patch_file], cwd=repo_dir, check=True)
    finally:
        os.unlink(patch_file)
