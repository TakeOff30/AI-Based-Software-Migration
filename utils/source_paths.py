"""Which paths are tests and which are production source, per ecosystem.

One rule set shared by the test-edit gate (``graph/test_edit_gate.py``), the
patch reviewer's fast path, the CodeQL row split (production vs test harness) and
the case-study scorer, so "a test file" means the same thing everywhere for
Python (PyPI) and Java (Maven) repositories.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePath, PurePosixPath
from typing import Literal

Ecosystem = Literal["pypi", "maven"]

SOURCE_SUFFIX: dict[str, str] = {"pypi": ".py", "maven": ".java"}

_TEST_DIR_NAMES = frozenset({"test", "tests", "testing"})

#: Directories that never hold migration targets, shared by both ecosystems.
_EXCLUDED_DIR_NAMES = frozenset(
    {".eggs", ".git", ".tox", ".venv", "__pycache__", "build", "dist", "node_modules", "site-packages", "venv"}
)
_EXCLUDED_BY_ECOSYSTEM: dict[str, frozenset[str]] = {
    "pypi": _EXCLUDED_DIR_NAMES,
    "maven": _EXCLUDED_DIR_NAMES | {"target", ".mvn"},
}

_JAVA_TEST_STEM_SUFFIXES = ("Test", "Tests", "TestCase", "IT")


def excluded_dir_names(ecosystem: str) -> frozenset[str]:
    """Directory names that never hold migration targets (dependency trees, build output, VCS)."""
    return _EXCLUDED_BY_ECOSYSTEM[ecosystem]


def is_git_path(path: str | PurePath) -> bool:
    """Inside a `.git` directory: repository history, which no agent reads or writes."""
    return ".git" in PurePath(path).parts


def _java_test_name(name: str) -> bool:
    stem = name[: -len(".java")] if name.endswith(".java") else name
    return stem.startswith("Test") or stem.endswith(_JAVA_TEST_STEM_SUFFIXES)


def _python_test_name(name: str) -> bool:
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def is_test_path(path: str | PurePath, ecosystem: str = "pypi") -> bool:
    """True when ``path`` (repo-relative, or a bare filename) belongs to the test tree.

    A parent directory named ``test``, ``tests`` or ``testing`` marks the whole
    subtree as tests in both ecosystems; the file name rules are per ecosystem.
    """
    parts = PurePath(path).parts
    if not parts:
        return False
    if any(part in _TEST_DIR_NAMES for part in parts[:-1]):
        return True
    name = parts[-1]
    if ecosystem == "maven":
        return _java_test_name(name)
    return _python_test_name(name)


def _is_source_file(path: PurePath, ecosystem: str) -> bool:
    return path.suffix == SOURCE_SUFFIX[ecosystem] and not set(path.parts) & _EXCLUDED_BY_ECOSYSTEM[ecosystem]


def is_production_source_file(path: PurePath, ecosystem: str = "pypi") -> bool:
    """A repo-relative path that CodeQL rows may point at and the migrator may edit."""
    return _is_source_file(path, ecosystem) and not is_test_path(path, ecosystem)


def is_test_source_file(path: PurePath, ecosystem: str = "pypi") -> bool:
    """Test code (not test data): the files whose oracle the test-edit gate can check."""
    return _is_source_file(path, ecosystem) and is_test_path(path, ecosystem)


def is_protected(relative: str, protected_paths: Sequence[str]) -> bool:
    """Whether a repository-relative path lies in one of `protected_paths` (the oracle's old place, say)."""
    parts = PurePosixPath(relative).parts
    return any(parts[: len(PurePosixPath(p).parts)] == PurePosixPath(p).parts for p in protected_paths)
