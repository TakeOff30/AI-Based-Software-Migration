"""Language-neutral test oracle model and the before/after comparison.

A test file is reduced to its oracle: the test names, per test the assert
fingerprints, the parametrized cases and the skip markers. A fingerprint keeps
an assert's operators, literals, assertion form and exception types, and folds
every other subtree into a hole, so an accessor change such as
``r.get_json()`` -> ``r.json()`` is invisible while a changed expected value is not.

Where a checker can follow the test's locals, an assert also carries its inputs: the
literals and fields that reach it through those locals. An edited assert must keep
every old input, so passing a different object to the call that computes the actual
value is caught even though the assert's own text did not change.

An exception type from the outgoing library may only become an allowed replacement:
a type from a replacement prefix (the target library or the project's own package),
or, where the language checker allows it, a specific builtin. A class the test file
defines itself, or imports from a test helper, never qualifies.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from itertools import product
from typing import TypeVar

_Item = TypeVar("_Item", bound=Hashable)

HOLE = "·"
#: An exception type from the outgoing library; it may become an allowed replacement type.
LIBRARY_TYPE = "⟨LIB⟩"


def builtin_type(name: str) -> str:
    return f"⟨BUILTIN:{name}⟩"


def other_type(qualified: str) -> str:
    return f"⟨TYPE:{qualified}⟩"


def replacement_type(qualified: str) -> str:
    """A type from a replacement prefix: the target library or the project's own package."""
    return f"⟨TARGET:{qualified}⟩"


@dataclass(frozen=True)
class TestOracle:
    __test__ = False

    asserts: tuple[str, ...] = ()
    #: Per assert, the inputs that reach it through the test's locals; empty when the checker follows none.
    assert_inputs: tuple[frozenset[str], ...] = ()
    #: One fingerprint per parametrized case; empty for a plain test.
    cases: tuple[str, ...] = ()
    #: The case fingerprints per parametrize decorator; the runner collects their product.
    case_groups: tuple[tuple[str, ...], ...] = ()
    skips: tuple[str, ...] = ()

    def node_ids(self, name: str) -> list[str]:
        """One id per collected case, by position: a changed value is ``test_data_changed``, not a lost id."""
        if not self.case_groups:
            return [name]
        positions = (range(len(group)) for group in self.case_groups)
        return [f"{name}[{'-'.join(map(str, combination))}]" for combination in product(*positions)]


@dataclass(frozen=True)
class TestFileOracle:
    __test__ = False

    tests: dict[str, TestOracle] = field(default_factory=dict)
    #: Skip markers outside a test: module ``pytestmark``, class decorators.
    scope_skips: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def node_ids(self) -> list[str]:
        return [node_id for name, test in self.tests.items() for node_id in test.node_ids(name)]


def _with_inputs(test: TestOracle) -> list[tuple[str, frozenset[str]]]:
    inputs = test.assert_inputs or (frozenset(),) * len(test.asserts)
    return list(zip(test.asserts, inputs, strict=True))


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


#: What a library exception type may become when the checker allows no builtins.
TARGET_ONLY_PATTERN = r"(?:⟨LIB⟩|⟨TARGET:[^⟩]*⟩)"


def _fingerprint_matches(old: str, new: str, replacement_pattern: str) -> bool:
    if old == new:
        return True
    if LIBRARY_TYPE not in old:
        return False
    pattern = re.escape(old).replace(re.escape(LIBRARY_TYPE), replacement_pattern)
    return re.fullmatch(pattern, new) is not None


def unmatched(old: Sequence[str], new: Sequence[str], replacement_pattern: str = TARGET_ONLY_PATTERN) -> list[str]:
    """Old fingerprints with no counterpart in ``new`` (multiset inclusion)."""
    return _unmatched(old, new, lambda o, n: _fingerprint_matches(o, n, replacement_pattern))


def _unmatched(old: Sequence[_Item], new: Sequence[_Item], matches: Callable[[_Item, _Item], bool]) -> list[_Item]:
    """Exact matches are taken first so a looser match never steals the counterpart of an identical item."""
    available = Counter(new)
    pending: list[_Item] = []
    for item in old:
        if available[item] > 0:
            available[item] -= 1
        else:
            pending.append(item)
    missing: list[_Item] = []
    for item in pending:
        match = next((c for c, n in available.items() if n > 0 and matches(item, c)), None)
        if match is None:
            missing.append(item)
        else:
            available[match] -= 1
    return missing


def _added_markers(old: Sequence[str], new: Sequence[str]) -> list[str]:
    return sorted((Counter(new) - Counter(old)).elements())


class OracleChecker(ABC):
    """Extracts a ``TestFileOracle`` per language; the comparison is shared.

    ``library_prefixes`` are the import roots / package prefixes of the outgoing
    library: an exception type imported from them is masked as ``LIBRARY_TYPE``.
    ``replacement_prefixes`` (target library, the project's own package) mark the
    types such an exception may become.
    """

    #: Regex alternatives a ``LIBRARY_TYPE`` fingerprint may turn into.
    replacement_pattern: str = TARGET_ONLY_PATTERN

    def __init__(self, library_prefixes: Sequence[str] = (), replacement_prefixes: Sequence[str] = ()) -> None:
        self._library_prefixes = tuple(library_prefixes)
        self._replacement_prefixes = tuple(replacement_prefixes)

    @abstractmethod
    def extract(self, source: str) -> TestFileOracle:
        """Raise ``OracleParseError`` when ``source`` does not parse."""

    def is_library_name(self, qualified: str) -> bool:
        return _under(qualified, self._library_prefixes)

    def is_replacement_name(self, qualified: str) -> bool:
        return _under(qualified, self._replacement_prefixes)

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
        kept = [node_id for name, test in old.tests.items() if name in new.tests for node_id in test.node_ids(name)]
        missing = unmatched(kept, new.node_ids())
        if missing:
            violations.append(OracleViolation("node_ids_missing", ", ".join(missing)))
        return violations

    def _compare_test(self, name: str, old: TestOracle, new: TestOracle) -> list[OracleViolation]:
        violations: list[OracleViolation] = []
        missing_cases = unmatched(old.cases, new.cases, self.replacement_pattern)
        if missing_cases:
            violations.append(
                OracleViolation("test_data_changed", f"missing case(s) {', '.join(missing_cases)}", name)
            )
        reason = "assert_removed" if len(new.asserts) < len(old.asserts) else "assert_changed"
        reshaped = unmatched(old.asserts, new.asserts, self.replacement_pattern)
        for fingerprint in reshaped:
            violations.append(
                OracleViolation(reason, f"`{fingerprint}` is gone; new asserts: {list(new.asserts)}", name)
            )
        violations.extend(self._changed_inputs(name, old, new, reshaped))
        added = _added_markers(old.skips, new.skips)
        if added:
            violations.append(OracleViolation("skip_added", ", ".join(added), name))
        return violations

    def _changed_inputs(
        self, name: str, old: TestOracle, new: TestOracle, reshaped: list[str]
    ) -> list[OracleViolation]:
        """Asserts whose shape survived but whose every counterpart lost one of the old inputs."""
        old_asserts, new_asserts = _with_inputs(old), _with_inputs(new)
        lost = _unmatched(
            old_asserts,
            new_asserts,
            lambda o, n: _fingerprint_matches(o[0], n[0], self.replacement_pattern) and o[1] <= n[1],
        )
        already = Counter(reshaped)
        violations: list[OracleViolation] = []
        for fingerprint, inputs in lost:
            if already[fingerprint] > 0:
                already[fingerprint] -= 1
                continue
            # The k-th assert of a shape is compared with the k-th new one of that shape, as written.
            ordinal = [a for a in old_asserts if a[0] == fingerprint].index((fingerprint, inputs))
            same_shape = [n for f, n in new_asserts if _fingerprint_matches(fingerprint, f, self.replacement_pattern)]
            counterpart = same_shape[ordinal] if ordinal < len(same_shape) else min(same_shape, key=len)
            violations.append(
                OracleViolation(
                    "assert_input_changed",
                    f"`{fingerprint}` no longer reads {sorted(inputs - counterpart)}",
                    name,
                )
            )
        return violations


def _under(qualified: str, prefixes: Sequence[str]) -> bool:
    return any(qualified == p or qualified.startswith(f"{p}.") for p in prefixes)
