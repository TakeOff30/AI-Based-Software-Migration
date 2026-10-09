"""Benchmark repos get both the setup patch and the test patch, p0 style like upstream."""

import subprocess
from pathlib import Path

from evaluation import task_loader

SETUP_PATCH = """\
--- requirements.txt
+++ requirements.txt
@@ -1 +1 @@
-numpy==1.26.4
+numpy
"""

TEST_PATCH = """\
--- tests/modelo/test_dificultad.py
+++ tests/modelo/test_dificultad.py
@@ -1,2 +1,2 @@
-from numpy import NaN
+from numpy import nan
 from numpy import isnan
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@local", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True,
    )


def _make_upstream_repo(root: Path) -> tuple[Path, str]:
    repo = root / "upstream"
    (repo / "tests" / "modelo").mkdir(parents=True)
    (repo / "requirements.txt").write_text("numpy==1.26.4\n")
    (repo / "tests" / "modelo" / "test_dificultad.py").write_text(
        "from numpy import NaN\nfrom numpy import isnan\n"
    )
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    return repo, sha


def test_prepare_task_repo_applies_setup_and_test_patches_with_p0_paths(tmp_path: Path):
    upstream, sha = _make_upstream_repo(tmp_path)
    task = {
        "repo_name": "org/proj",
        "repo_url": str(upstream),
        "commit_hash": sha,
        "patch": SETUP_PATCH,
        "test_patch": TEST_PATCH,
    }

    source, target = task_loader.prepare_task_repo(task, tmp_path / "ws")

    assert (source / "requirements.txt").read_text() == "numpy==1.26.4\n"
    assert (target / "requirements.txt").read_text() == "numpy\n"
    assert (target / "tests" / "modelo" / "test_dificultad.py").read_text().startswith(
        "from numpy import nan\n"
    )


def test_prepare_task_repo_tolerates_a_missing_test_patch(tmp_path: Path):
    upstream, sha = _make_upstream_repo(tmp_path)
    task = {"repo_name": "org/proj", "repo_url": str(upstream), "commit_hash": sha,
            "patch": SETUP_PATCH, "test_patch": ""}

    _, target = task_loader.prepare_task_repo(task, tmp_path / "ws")

    assert (target / "requirements.txt").read_text() == "numpy\n"


def test_poetry_tasks_relock_after_the_mirror_source_is_injected():
    dockerfile = (
        "FROM python:3.12\n"
        "RUN printf '\\n[[tool.poetry.source]]\\n' >> pyproject.toml\n"
        "RUN bash /work/setup_repo.sh\n"
    )
    lines = task_loader.prepare_task_dockerfile_text(dockerfile).splitlines()

    assert lines[1].startswith("RUN printf")
    assert lines[2] == "RUN pip install poetry && rm -f poetry.lock && poetry lock --no-interaction"
    assert lines[3] == "RUN bash /work/setup_repo.sh"


def test_a_dockerfile_without_a_poetry_mirror_is_untouched():
    dockerfile = "FROM python:3.12\nRUN bash setup.sh\n"
    assert task_loader.prepare_task_dockerfile_text(dockerfile) == dockerfile


def test_prepare_task_repo_can_leave_the_test_migration_to_the_agent(tmp_path: Path):
    upstream, sha = _make_upstream_repo(tmp_path)
    task = {"repo_name": "org/proj", "repo_url": str(upstream), "commit_hash": sha,
            "patch": SETUP_PATCH, "test_patch": TEST_PATCH}

    _, target = task_loader.prepare_task_repo(task, tmp_path / "ws", apply_test_patch=False)

    assert (target / "requirements.txt").read_text() == "numpy\n"
    assert (target / "tests" / "modelo" / "test_dificultad.py").read_text().startswith("from numpy import NaN\n")
