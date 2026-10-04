"""Language-neutral test oracle model and the before/after comparison.

A test file is reduced to its oracle: the test names, per test the assert
fingerprints, the parametrized cases and the skip markers. A fingerprint keeps
an assert's operators, literals, assertion form and exception types, and folds
every other subtree into a hole, so an accessor change such as
``r.get_json()`` -> ``r.json()`` is invisible while a changed expected value is not.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

HOLE = "·"
#: An exception type from the outgoing library; it may become any non-builtin type.
LIBRARY_TYPE = "⟨LIB⟩"


def builtin_type(name: str) -> str:
    return f"⟨BUILTIN:{name}⟩"


def other_type(qualified: str) -> str:
    return f"⟨TYPE:{qualified}⟩"


_LIBRARY_TYPE_PATTERN = r"(?:⟨LIB⟩|⟨TYPE:[^⟩]*⟩)"


@dataclass(frozen=True)
class TestOracle:
    __test__ = False

    asserts: tuple[str, ...] = ()
    #: One fingerprint per parametrized case; empty for a plain test.
    cases: tuple[str, ...] = ()
    #: How many test cases the runner collects: the product of the parametrize lists.
    case_count: int = 1
    skips: tuple[str, ...] = ()


@dataclass(frozen=True)
class TestFileOracle:
    __test__ = False

    tests: dict[str, TestOracle] = field(default_factory=dict)
    #: Skip markers outside a test: module ``pytestmark``, class decorators.
    scope_skips: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def test_count(self) -> int:
        return sum(test.case_count for test in self.tests.values())


@dataclass(frozen=True)
class OracleViolation:
    reason: str
    detail: str
    test: str | None = None

    def describe(self) -> str:
        where = f"{self.test}: " if self.test else ""
        return f"{where}{self.reason}: {self.detail}"


class OracleParseError(Exception):
    """The source cannot be parsed, so its oracle is unknown."""


def _fingerprint_matches(old: str, new: str) -> bool:
    if old == new:
        return True
    if LIBRARY_TYPE not in old:
        return False
    pattern = re.escape(old).replace(re.escape(LIBRARY_TYPE), _LIBRARY_TYPE_PATTERN)
    return re.fullmatch(pattern, new) is not None


def unmatched(old: Sequence[str], new: Sequence[str]) -> list[str]:
    """Old fingerprints with no counterpart in ``new`` (multiset inclusion).

    Exact matches are taken first so a library wildcard never steals the
    counterpart of an identical fingerprint.
    """
    available = Counter(new)
    pending: list[str] = []
    for fingerprint in old:
        if available[fingerprint] > 0:
            available[fingerprint] -= 1
        else:
            pending.append(fingerprint)
    missing: list[str] = []
    for fingerprint in pending:
        match = next((c for c, n in available.items() if n > 0 and _fingerprint_matches(fingerprint, c)), None)
        if match is None:
            missing.append(fingerprint)
        else:
            available[match] -= 1
    return missing


def _added_markers(old: Sequence[str], new: Sequence[str]) -> list[str]:
    return sorted((Counter(new) - Counter(old)).elements())


class OracleChecker(ABC):
    """Extracts a ``TestFileOracle`` per language; the comparison is shared.

    ``library_prefixes`` are the import roots / package prefixes of the outgoing
    library: an exception type imported from them is masked as ``LIBRARY_TYPE``.
    """

    def __init__(self, library_prefixes: Sequence[str] = ()) -> None:
        self._library_prefixes = tuple(library_prefixes)

    @abstractmethod
    def extract(self, source: str) -> TestFileOracle:
        """Raise ``OracleParseError`` when ``source`` does not parse."""

    def is_library_name(self, qualified: str) -> bool:
        return any(qualified == p or qualified.startswith(f"{p}.") for p in self._library_prefixes)

    def compare(self, before: str, after: str) -> list[OracleViolation]:
        try:
            old = self.extract(before)
        except OracleParseError:
            old = TestFileOracle()
        try:
            new = self.extract(after)
        except OracleParseError as exc:
            return [OracleViolation("parse_error", str(exc))]

        violations: list[OracleViolation] = []
        for name, old_test in old.tests.items():
            new_test = new.tests.get(name)
            if new_test is None:
                violations.append(OracleViolation("test_removed", "the test no longer exists", name))
                continue
            violations.extend(self._compare_test(name, old_test, new_test))
        for scope, old_skips in old.scope_skips.items():
            added = _added_markers(old_skips, new.scope_skips.get(scope, ()))
            if added:
                violations.append(OracleViolation("skip_added", f"{scope}: {', '.join(added)}"))
        for scope, new_skips in new.scope_skips.items():
            if scope not in old.scope_skips and new_skips:
                violations.append(OracleViolation("skip_added", f"{scope}: {', '.join(new_skips)}"))
        if new.test_count < old.test_count:
            violations.append(
                OracleViolation("test_count_decreased", f"{old.test_count} -> {new.test_count} test cases")
            )
        return violations

    @staticmethod
    def _compare_test(name: str, old: TestOracle, new: TestOracle) -> list[OracleViolation]:
        violations: list[OracleViolation] = []
        missing_cases = unmatched(old.cases, new.cases)
        if missing_cases:
            violations.append(
                OracleViolation("test_data_changed", f"missing case(s) {', '.join(missing_cases)}", name)
            )
        reason = "assert_removed" if len(new.asserts) < len(old.asserts) else "assert_changed"
        for fingerprint in unmatched(old.asserts, new.asserts):
            violations.append(
                OracleViolation(reason, f"`{fingerprint}` is gone; new asserts: {list(new.asserts)}", name)
            )
        added = _added_markers(old.skips, new.skips)
        if added:
            violations.append(OracleViolation("skip_added", ", ".join(added), name))
        return violations
