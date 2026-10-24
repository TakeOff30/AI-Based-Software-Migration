"""A test run leaves the tree as it found it: files the tests write do not become part of the migration."""

import subprocess
from pathlib import Path

from tools.execution import run_tests


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_files_a_test_run_creates_are_removed_and_earlier_ones_kept(tmp_path: Path):
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("target/\n", encoding="utf-8")
    (tmp_path / "Main.java").write_text("class Main {}\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "base")
    (tmp_path / "Compat.java").write_text("class Compat {}\n", encoding="utf-8")

    result = run_tests("mkdir -p sql target && echo 1 > sql/soft_version && echo x > target/out.class", str(tmp_path))

    assert result["passed"]
    assert not (tmp_path / "sql" / "soft_version").exists()
    assert (tmp_path / "Compat.java").exists() and (tmp_path / "target" / "out.class").exists()


def test_a_directory_outside_git_runs_as_before(tmp_path: Path):
    result = run_tests("echo 1 > out.txt", str(tmp_path))

    assert result["passed"] and (tmp_path / "out.txt").exists()
