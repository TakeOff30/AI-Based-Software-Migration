"""The checkouts of one subject inside one study's workspace.

    workspace/<study>/<subject>/
        upstream-<key>/            full clone, the only place with upstream history; no agent sees it
        untouched-<key>/<owner>__<repo>   base commit, no setup patch (the environment before the change)
        source-<key>/<owner>__<repo>      untouched + setup patches, one commit
        rep<N>/<owner>__<repo>            the agent's tree: a copy of source, one commit (the baseline)

Each cached tree's folder name carries the hash of what it is made of (`Subject.untouched_key`,
`Subject.source_key`), so a changed base commit or setup patch builds a new tree instead of
reusing a stale one. A tree is built under a temporary name and renamed when complete.
"""

from __future__ import annotations

import difflib
import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from typing import Callable

from graph.test_edit_gate import PYTEST_CONFIG_FILES, is_root_conftest, pytest_section, restore_pytest_section
from utils.source_paths import is_protected
from models.testing import TestEditRecord

from .subject import Subject

_COMMITTER = ["-c", "user.email=case-study@local", "-c", "user.name=case-study", "-c", "commit.gpgsign=false"]
_KEY_LENGTH = 16


def _git(args: list[str], cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def commit_all(tree: Path, message: str) -> str:
    """Make `tree` a fresh repository whose one commit holds every file; returns its SHA."""
    shutil.rmtree(tree / ".git", ignore_errors=True)
    _git(["init", "--quiet", "--initial-branch=main"], tree)
    _git(["add", "-A", "--force"], tree)
    _git([*_COMMITTER, "commit", "--quiet", "--allow-empty", "--no-verify", "-m", message], tree)
    return _git(["rev-parse", "HEAD"], tree).strip()


class SubjectWorkspace:
    def __init__(self, study_workspace: Path, subject: Subject) -> None:
        self._subject = subject
        self.root = Path(study_workspace) / subject.id

    def untouched(self) -> Path:
        return self._cached(f"untouched-{self._subject.untouched_key()[:_KEY_LENGTH]}", self._build_untouched)

    def source(self) -> Path:
        return self._cached(f"source-{self._subject.source_key()[:_KEY_LENGTH]}", self._build_source)

    def fresh_target(self, rep: int) -> tuple[Path, str]:
        """A new agent tree for repetition `rep` and the SHA of its baseline commit."""
        target = self.root / f"rep{rep}" / self._subject.checkout_name
        shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.source(), target, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        return target, commit_all(target, "case-study baseline")

    def codeql_dir(self, label: str) -> Path:
        path = self.root / f"codeql_{label}"
        shutil.rmtree(path, ignore_errors=True)
        return path

    def _cached(self, folder: str, build: Callable[[Path], None]) -> Path:
        final = self.root / folder / self._subject.checkout_name
        if final.is_dir():
            return final
        staging = self.root / f"{folder}.tmp-{os.getpid()}"
        shutil.rmtree(staging, ignore_errors=True)
        tree = staging / self._subject.checkout_name
        tree.mkdir(parents=True)
        build(tree)
        try:
            os.replace(staging, self.root / folder)
        except OSError:
            shutil.rmtree(staging, ignore_errors=True)  # another process finished the same tree first
        return final

    def _upstream(self) -> Path:
        clone = self.root / f"upstream-{self._subject.untouched_key()[:_KEY_LENGTH]}"
        if not (clone / ".git").is_dir():
            shutil.rmtree(clone, ignore_errors=True)
            clone.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "clone", "--quiet", "--no-checkout", self._subject.repo_url, str(clone)], check=True)
        return clone

    def _build_untouched(self, tree: Path) -> None:
        archive = subprocess.run(
            ["git", "archive", "--format=tar", self._subject.base_commit],
            cwd=self._upstream(), check=True, capture_output=True,
        ).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tree, filter="data")

    def _build_source(self, tree: Path) -> None:
        shutil.rmtree(tree)
        shutil.copytree(self.untouched(), tree, symlinks=True)
        _git(["init", "--quiet"], tree)
        for patch in self._subject.build.setup_patches:
            _git(["apply", "-p0", str(patch)], tree)
        commit_all(tree, "case-study source: base commit plus setup patches")


def agent_diff(target: Path, baseline_sha: str) -> str:
    """Everything the agent changed since the baseline commit, new files included, even if it committed."""
    _git(["add", "-A"], target)
    return _git(["diff", "--cached", "--no-renames", baseline_sha], target)


def restore_harness_files(target: Path, baseline_sha: str, protected_paths: list[str]) -> list[TestEditRecord]:
    """Put back protected test paths and pytest configuration the agent changed; one record per file.

    The pipeline's gate refuses these edits as they happen; this pass also covers the Gemini CLI, which
    edits the tree directly, and anything that reached the tree some other way.
    """
    changed = set(_git(["diff", "--name-only", "--no-renames", baseline_sha], target).split())
    changed |= set(_git(["ls-files", "--others", "--exclude-standard"], target).split())
    records: list[TestEditRecord] = []
    for relative in sorted(changed):
        path = target / relative
        original = _show(target, baseline_sha, relative)
        current = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
        name = PurePosixPath(relative).name
        if is_protected(relative, protected_paths):
            reason, restored = "protected_path", original
        elif name in PYTEST_CONFIG_FILES or is_root_conftest(relative, target):
            reason, restored = "pytest_config", original
        elif current is not None and pytest_section(name, current) != pytest_section(name, original):
            reason, restored = "pytest_config", restore_pytest_section(name, current, original or "")
        else:
            continue
        if restored is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(restored, encoding="utf-8")
        records.append(TestEditRecord(
            wave=0, file_path=relative, verdict="rejected", reasons=[reason],
            details=[f"{relative}: restored to the baseline by the harness after the run"],
            diff="".join(difflib.unified_diff((original or "").splitlines(True), (current or "").splitlines(True),
                                              relative, relative)),
        ))
    return records


def _show(target: Path, sha: str, relative: str) -> str | None:
    proc = subprocess.run(["git", "show", f"{sha}:{relative}"], cwd=target, capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else None
