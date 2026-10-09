"""The one place where a patch to a test file is allowed, refused or reverted.

Every patch of a batch passes through ``TestEditGate.guard`` on its way to
disk. Production files go straight through. A test file is refused under
``test_edit_policy = "forbid"``. Under ``"harness_only"`` it is applied, its
oracle is compared with the file in the untouched source repository, and on
any violation the file is put back to its pre-apply content.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from graph.codeql_code_reviewer import scan_targets
from graph.oracle import OracleChecker, OracleViolation, checker_for
from models import PatchResult
from models.input_layer import MigrationSpec
from models.testing import TestEditRecord
from utils import log_write
from utils.source_paths import is_test_path, is_test_source_file

FORBIDDEN_MESSAGE = (
    "test_edit_policy=forbid: test files may not be edited in this run. "
    "Make the tests pass by fixing production code."
)
TEST_DATA_MESSAGE = (
    "test data files hold expected values and are never edited; only test source files "
    "may be migrated, under the oracle check."
)
HARNESS_RULE = (
    "Migrate only harness code (setup, fixtures, mocks, calls); keep every test name, "
    "assert, expected value and exception type, and add no skip."
)


class TestEditGate:
    __test__ = False

    def __init__(self, spec: MigrationSpec, wave: int, checker: OracleChecker | None = None) -> None:
        self._spec = spec
        self._wave = wave
        self._target_root = Path(spec.target_repo_path).resolve()
        self._source_root = Path(spec.source_repo_path).resolve()
        self._checker = checker
        self.records: list[TestEditRecord] = []

    def guard(self, path: Path, unified_diff: str, apply: Callable[[], PatchResult]) -> PatchResult:
        relative = self._relative_test_path(path)
        if relative is None:
            return apply()
        if self._spec.test_edit_policy == "forbid":
            return self._refuse(path, relative, unified_diff, FORBIDDEN_MESSAGE)
        if not is_test_source_file(Path(relative), self._spec.ecosystem):
            return self._refuse(path, relative, unified_diff, f"{relative}: {TEST_DATA_MESSAGE}")
        return self._apply_checked(path, relative, unified_diff, apply)

    def _refuse(self, path: Path, relative: str, unified_diff: str, message: str) -> PatchResult:
        self._record(relative, "forbidden", unified_diff, [])
        return PatchResult(file_path=str(path), status="rejected", error=message)

    def _apply_checked(
        self, path: Path, relative: str, unified_diff: str, apply: Callable[[], PatchResult]
    ) -> PatchResult:
        pre_apply = path.read_text(encoding="utf-8") if path.is_file() else None
        result = apply()
        if result.status != "applied":
            return result
        violations = self._oracle_checker().compare(self._original(relative), path.read_text(encoding="utf-8"))
        if not violations:
            self._record(relative, "accepted", unified_diff, [])
            return result
        # Restore what was on disk before this patch, so earlier accepted harness edits survive.
        if pre_apply is None:
            path.unlink()
        else:
            path.write_text(pre_apply, encoding="utf-8")
        self._record(relative, "rejected", unified_diff, violations)
        detail = "; ".join(v.describe() for v in violations)
        return PatchResult(
            file_path=str(path),
            status="rejected",
            error=f"Oracle check reverted {relative}: {detail}. {HARNESS_RULE}",
        )

    def _relative_test_path(self, path: Path) -> str | None:
        try:
            relative = path.resolve().relative_to(self._target_root)
        except ValueError:
            return None
        return relative.as_posix() if is_test_path(relative, self._spec.ecosystem) else None

    def _original(self, relative: str) -> str:
        """The file as the run started; a test file the agent created has no oracle to keep."""
        original = self._source_root / relative
        return original.read_text(encoding="utf-8") if original.is_file() else ""

    def _oracle_checker(self) -> OracleChecker:
        if self._checker is None:
            prefixes = [prefix for target in scan_targets(self._spec) for prefix in target.prefixes]
            self._checker = checker_for(self._spec.ecosystem, prefixes)
        return self._checker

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
