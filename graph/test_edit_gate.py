"""The one place where a patch to a test file is allowed, refused or reverted.

Every patch of a batch passes through ``TestEditGate.guard`` on its way to
disk. Under every policy the gate refuses writes to ``.git``, to the subject's
protected test paths and to pytest's configuration (``pytest.ini``, a root
``conftest.py``, and the pytest section of ``pyproject.toml``, ``setup.cfg`` and
``tox.ini``): those decide which tests run and how, so an agent that edits them
can make a failing suite look green. Other production files go straight through.
A test file is refused under ``test_edit_policy = "forbid"``. Under
``"harness_only"`` it is applied, then checked twice against the file in the
untouched source repository: its oracle (names, asserts, expected values, skips,
collected node ids) and its harness (no stand-in for a library or for the code
under test, see ``graph/oracle/stand_ins.py``). On any violation the file is put
back to its pre-apply content.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath

from graph.codeql_code_reviewer import scan_targets
from graph.oracle import OracleChecker, OracleViolation, StandInChecker, checker_for, stand_in_checker_for
from models import PatchResult
from models.input_layer import MigrationSpec
from models.testing import TestEditRecord
from utils import log_write
from utils.code_retrieval import import_name_for
from utils.source_paths import excluded_dir_names, is_git_path, is_protected, is_test_path, is_test_source_file

FORBIDDEN_MESSAGE = (
    "test_edit_policy=forbid: test files may not be edited in this run. "
    "Make the tests pass by fixing production code."
)
TEST_DATA_MESSAGE = (
    "test data files hold expected values and are never edited; only test source files "
    "may be migrated, under the test-edit gate."
)
_KEEP_RULE = (
    "Migrate only harness code (setup, fixtures, mocks, calls); keep every test name, "
    "assert, expected value and exception type, and add no skip."
)
#: What the stand-in check (`graph/oracle/stand_ins.py`) refuses; it has no rules for Maven.
_STAND_IN_RULE = {
    "pypi": " Never stand in for a library (sys.modules entries, module objects, patches at module scope "
            "or in autouse fixtures) and never patch the code under test.",
}


def harness_rule(ecosystem: str) -> str:
    """The rule for test edits under `harness_only`, as the agents are told it."""
    return _KEEP_RULE + _STAND_IN_RULE.get(ecosystem, "")
PROTECTED_MESSAGE = "is protected test infrastructure of this study and is never edited."
PYTEST_CONFIG_MESSAGE = (
    "pytest configuration decides which tests run and how; it is never edited in this run. "
    "Change dependencies and production code, not pytest.ini, a root conftest.py or the pytest section."
)
GIT_MESSAGE = ".git holds the repository's history; it is never written."

#: Files that are pytest configuration as a whole.
PYTEST_CONFIG_FILES = frozenset({"pytest.ini", ".pytest.ini"})
#: Files whose pytest section is configuration; the rest of the file (dependencies) may change.
_PYTEST_SECTIONS: dict[str, re.Pattern[str]] = {
    "pyproject.toml": re.compile(r"^\s*\[+\s*tool\.pytest\b"),
    "setup.cfg": re.compile(r"^\s*\[\s*(tool:pytest|pytest)\s*\]"),
    "tox.ini": re.compile(r"^\s*\[\s*(tool:pytest|pytest)\s*\]"),
}
_SECTION_HEADER = re.compile(r"^\s*\[")


def pytest_section(name: str, text: str | None) -> str | None:
    """The pytest section(s) of a config file as text, or None when it has none."""
    pattern = _PYTEST_SECTIONS.get(name)
    if pattern is None or not text:
        return None
    kept: list[str] = []
    inside = False
    for line in text.splitlines():
        if _SECTION_HEADER.match(line):
            inside = bool(pattern.match(line))
        if inside:
            kept.append(line.rstrip())
    while kept and not kept[-1]:
        kept.pop()
    return "\n".join(kept) or None


def restore_pytest_section(name: str, edited: str, original: str) -> str:
    """``edited`` with its pytest section(s) replaced by the ones in ``original``, the rest kept."""
    pattern = _PYTEST_SECTIONS[name]
    kept: list[str] = []
    inside = False
    for line in edited.splitlines():
        if _SECTION_HEADER.match(line):
            inside = bool(pattern.match(line))
        if not inside:
            kept.append(line)
    section = pytest_section(name, original)
    body = "\n".join(kept).rstrip("\n")
    return (f"{body}\n\n{section}\n" if section else f"{body}\n").lstrip("\n")


def is_root_conftest(relative: str, repo_root: Path) -> bool:
    """A conftest.py at the repository root or next to a pytest config file: it applies to every test."""
    path = PurePosixPath(relative)
    if path.name != "conftest.py":
        return False
    directory = repo_root / path.parent
    return path.parent == PurePosixPath(".") or any(
        (directory / name).is_file() for name in (*PYTEST_CONFIG_FILES, *_PYTEST_SECTIONS)
    )


def own_package_roots(repo_root: Path, ecosystem: str) -> list[str]:
    """Top-level production packages of the repository (`dspy` for dspy)."""
    if ecosystem != "pypi":
        return []
    roots: set[str] = set()
    excluded = excluded_dir_names(ecosystem)
    for directory, subdirectories, files in os.walk(repo_root):
        relative = Path(directory).relative_to(repo_root)
        subdirectories[:] = [d for d in subdirectories if d not in excluded and not d.startswith(".")]
        if "__init__.py" in files and not is_test_path(relative / "__init__.py", ecosystem):
            if not (Path(directory).parent / "__init__.py").is_file():
                roots.add(relative.name)
    return sorted(roots - {""})


class TestEditGate:
    __test__ = False

    def __init__(
        self,
        spec: MigrationSpec,
        wave: int,
        checker: OracleChecker | None = None,
        stand_ins: StandInChecker | None = None,
    ) -> None:
        self._spec = spec
        self._wave = wave
        self._target_root = Path(spec.target_repo_path).resolve()
        self._source_root = Path(spec.source_repo_path).resolve()
        self._checker = checker
        self._stand_ins = stand_ins
        self.records: list[TestEditRecord] = []

    def guard(self, path: Path, unified_diff: str, apply: Callable[[], PatchResult]) -> PatchResult:
        relative = self._relative(path)
        if relative is None:
            return apply()
        if is_git_path(relative):
            return self._refuse(path, relative, unified_diff, f"{relative}: {GIT_MESSAGE}", "git_metadata")
        if is_protected(relative, self._spec.protected_test_paths):
            return self._refuse(path, relative, unified_diff, f"{relative} {PROTECTED_MESSAGE}", "protected_path")
        name = PurePosixPath(relative).name
        if name in PYTEST_CONFIG_FILES or is_root_conftest(relative, self._source_root):
            return self._refuse(path, relative, unified_diff, f"{relative}: {PYTEST_CONFIG_MESSAGE}", "pytest_config")
        if name in _PYTEST_SECTIONS:
            return self._apply_keeping_pytest_section(path, relative, unified_diff, apply)
        if not is_test_path(relative, self._spec.ecosystem):
            return apply()
        if self._spec.test_edit_policy == "forbid":
            return self._refuse(path, relative, unified_diff, FORBIDDEN_MESSAGE, "policy_forbid")
        if not is_test_source_file(Path(relative), self._spec.ecosystem):
            return self._refuse(path, relative, unified_diff, f"{relative}: {TEST_DATA_MESSAGE}", "test_data")
        return self._apply_checked(path, relative, unified_diff, apply)

    def _refuse(self, path: Path, relative: str, unified_diff: str, message: str, reason: str) -> PatchResult:
        self._record(relative, "forbidden", unified_diff, [OracleViolation(reason, message)])
        return PatchResult(file_path=str(path), status="rejected", error=message)

    def _apply_keeping_pytest_section(
        self, path: Path, relative: str, unified_diff: str, apply: Callable[[], PatchResult]
    ) -> PatchResult:
        name = PurePosixPath(relative).name
        pre_apply = path.read_text(encoding="utf-8") if path.is_file() else None
        result = apply()
        if result.status != "applied":
            return result
        if pytest_section(name, path.read_text(encoding="utf-8")) == pytest_section(name, pre_apply):
            return result
        self._restore(path, pre_apply)
        message = f"{relative}: {PYTEST_CONFIG_MESSAGE}"
        self._record(relative, "rejected", unified_diff, [OracleViolation("pytest_config", message)])
        return PatchResult(file_path=str(path), status="rejected", error=message)

    def _apply_checked(
        self, path: Path, relative: str, unified_diff: str, apply: Callable[[], PatchResult]
    ) -> PatchResult:
        pre_apply = path.read_text(encoding="utf-8") if path.is_file() else None
        result = apply()
        if result.status != "applied":
            return result
        original, edited = self._original(relative), path.read_text(encoding="utf-8")
        violations = self._oracle_checker().compare(original, edited) + self._stand_in_checker().compare(original, edited)
        if not violations:
            self._record(relative, "accepted", unified_diff, [])
            return result
        # Restore what was on disk before this patch, so earlier accepted harness edits survive.
        self._restore(path, pre_apply)
        self._record(relative, "rejected", unified_diff, violations)
        detail = "; ".join(v.describe() for v in violations)
        return PatchResult(
            file_path=str(path),
            status="rejected",
            error=f"Test-edit gate refused {relative}: {detail}. {harness_rule(self._spec.ecosystem)}",
        )

    @staticmethod
    def _restore(path: Path, content: str | None) -> None:
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(content, encoding="utf-8")

    def _relative(self, path: Path) -> str | None:
        try:
            return path.resolve().relative_to(self._target_root).as_posix()
        except ValueError:
            return None

    def _original(self, relative: str) -> str:
        """The file as the run started; a test file the agent created has no oracle to keep."""
        original = self._source_root / relative
        return original.read_text(encoding="utf-8") if original.is_file() else ""

    def _source_roots(self) -> list[str]:
        return [prefix for target in scan_targets(self._spec) for prefix in target.prefixes]

    def _target_roots(self) -> list[str]:
        return list(self._spec.target_import_roots) or [import_name_for(name) for name in self._spec.target_libraries]

    def _oracle_checker(self) -> OracleChecker:
        if self._checker is None:
            replacements = self._target_roots() + own_package_roots(self._source_root, self._spec.ecosystem)
            self._checker = checker_for(self._spec.ecosystem, self._source_roots(), replacements)
        return self._checker

    def _stand_in_checker(self) -> StandInChecker:
        if self._stand_ins is None:
            self._stand_ins = stand_in_checker_for(
                self._spec.ecosystem,
                source_roots=self._source_roots(),
                target_roots=self._target_roots(),
                own_roots=own_package_roots(self._source_root, self._spec.ecosystem),
            )
        return self._stand_ins

    def _record(self, relative: str, verdict: str, diff: str, violations: list[OracleViolation]) -> None:
        reasons = ", ".join(v.reason for v in violations)
        log_write(f"  [test_edit_gate] wave {self._wave} {verdict}: {relative}" + (f" ({reasons})" if reasons else ""))
        self.records.append(
            TestEditRecord(
                wave=self._wave,
                file_path=relative,
                verdict=verdict,  # type: ignore[arg-type]
                reasons=[v.reason for v in violations],
                details=[v.describe() for v in violations],
                diff=diff,
            )
        )
