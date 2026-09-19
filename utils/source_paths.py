"""Which paths are tests and which are production source, per ecosystem.

One rule set shared by the executor guard, ``apply_diff``, the CodeQL row filter
and the case-study scorer, so "never touch a test" means the same thing everywhere
for Python (PyPI) and Java (Maven) repositories.
"""

from __future__ import annotations

from pathlib import PurePath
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


def is_production_source_file(path: PurePath, ecosystem: str = "pypi") -> bool:
    """A repo-relative path that CodeQL rows may point at and the migrator may edit."""
    if path.suffix != SOURCE_SUFFIX[ecosystem]:
        return False
    if set(path.parts) & _EXCLUDED_BY_ECOSYSTEM[ecosystem]:
        return False
    return not is_test_path(path, ecosystem)
