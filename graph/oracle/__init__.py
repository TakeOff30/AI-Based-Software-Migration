"""Oracle preservation check for test files the migrator edited.

``checker_for(ecosystem, library_prefixes, replacement_prefixes)`` returns the
language's ``OracleChecker``; ``stand_in_checker_for`` the check that harness code
does not fake a library or the code under test. Adding a language is one new
subclass and one registry entry each.
"""

from __future__ import annotations

from collections.abc import Sequence

from graph.oracle.base import OracleChecker, OracleParseError, OracleViolation, TestFileOracle, TestOracle
from graph.oracle.java_checker import JavaOracleChecker
from graph.oracle.python_checker import PythonOracleChecker
from graph.oracle.stand_ins import NoStandInRules, PythonStandInChecker, StandInChecker

_CHECKERS: dict[str, type[OracleChecker]] = {
    "pypi": PythonOracleChecker,
    "maven": JavaOracleChecker,
}


def checker_for(
    ecosystem: str, library_prefixes: Sequence[str] = (), replacement_prefixes: Sequence[str] = ()
) -> OracleChecker:
    return _CHECKERS[ecosystem](library_prefixes, replacement_prefixes)


def stand_in_checker_for(
    ecosystem: str, *, source_roots: Sequence[str], target_roots: Sequence[str], own_roots: Sequence[str]
) -> StandInChecker:
    if ecosystem == "pypi":
        return PythonStandInChecker(source_roots, target_roots, own_roots)
    return NoStandInRules()


__all__ = [
    "OracleChecker",
    "OracleParseError",
    "OracleViolation",
    "StandInChecker",
    "TestFileOracle",
    "TestOracle",
    "checker_for",
    "stand_in_checker_for",
]
