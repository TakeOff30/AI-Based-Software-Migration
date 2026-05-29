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


def prepare_task_repo(task: dict, workspace_dir: Path) -> tuple[Path, Path]:
    escaped = task["repo_name"].replace("/", "__")

    source_path = workspace_dir / "source" / escaped
    target_path = workspace_dir / "target" / escaped

    _clone_at_commit(task["repo_url"], task["commit_hash"], source_path)

    if target_path.exists():
        shutil.rmtree(target_path)
    shutil.copytree(source_path, target_path)

    _apply_patch(task["patch"], target_path)

    return source_path, target_path


def build_task_dockerfile(task: dict, tmp_dir: Path) -> Path:
    escaped = task["repo_name"].replace("/", "__")
    dockerfile_path = tmp_dir / f"{escaped}.Dockerfile"
    dockerfile_path.write_text(task["dockerfile"])
    return dockerfile_path


def _clone_at_commit(repo_url: str, commit_hash: str, dest: Path) -> None:
    if dest.exists():
        return  # skip re-clone for resume support
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", repo_url, str(dest)], check=True)
    subprocess.run(["git", "checkout", commit_hash], cwd=dest, check=True)


def _apply_patch(patch: str, repo_dir: Path) -> None:
    """Apply a TimeMachine benchmark patch using full repo-relative paths (-p0)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as f:
        f.write(patch)
        patch_file = f.name
    try:
        result = subprocess.run(
            ["git", "apply", "-p0", "--whitespace=nowarn", "--verbose", patch_file],
            cwd=repo_dir,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                f"git apply failed in {repo_dir} (exit {result.returncode}).\n{detail}"
            )
    finally:
        os.unlink(patch_file)
