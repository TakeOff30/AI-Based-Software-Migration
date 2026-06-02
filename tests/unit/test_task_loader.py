"""Benchmark task loader: patch apply with nested repo paths."""

import subprocess
from pathlib import Path

import pytest

from evaluation.task_loader import _apply_patch


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "test"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )


def _write_and_commit(repo_dir: Path, rel_path: str, content: str) -> None:
    path = repo_dir / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", rel_path], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", f"add {rel_path}"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )


DOCS_REQUIREMENTS_PATCH = """\
--- docs/requirements.txt
+++ docs/requirements.txt
@@ -1 +1 @@
-old
+new
"""

GITHUB_REQUIREMENTS_PATCH = """\
--- .github/workflows/requirements.txt
+++ .github/workflows/requirements.txt
@@ -1 +1 @@
-old
+new
"""


def test_apply_patch_nested_docs_path(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _init_git_repo(repo_dir)
    _write_and_commit(repo_dir, "docs/requirements.txt", "old\n")

    _apply_patch(DOCS_REQUIREMENTS_PATCH, repo_dir)

    assert (repo_dir / "docs/requirements.txt").read_text(encoding="utf-8") == "new\n"


def test_apply_patch_nested_github_path(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _init_git_repo(repo_dir)
    _write_and_commit(repo_dir, ".github/workflows/requirements.txt", "old\n")

    _apply_patch(GITHUB_REQUIREMENTS_PATCH, repo_dir)

    assert (repo_dir / ".github/workflows/requirements.txt").read_text(encoding="utf-8") == "new\n"


def test_apply_patch_raises_with_verbose_detail(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _init_git_repo(repo_dir)
    _write_and_commit(repo_dir, "docs/requirements.txt", "old\n")

    with pytest.raises(RuntimeError, match="git apply failed"):
        _apply_patch("--- missing/file.txt\n+++ missing/file.txt\n", repo_dir)
