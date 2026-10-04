"""Oracle preservation check for test files the migrator edited.

``checker_for(ecosystem, library_prefixes)`` returns the language's
``OracleChecker``; adding a language is one new subclass and one registry entry.
"""

from __future__ import annotations

from collections.abc import Sequence

from graph.oracle.base import OracleChecker, OracleParseError, OracleViolation, TestFileOracle, TestOracle
from graph.oracle.java_checker import JavaOracleChecker
from graph.oracle.python_checker import PythonOracleChecker

_CHECKERS: dict[str, type[OracleChecker]] = {
    "pypi": PythonOracleChecker,
    "maven": JavaOracleChecker,
}


def checker_for(ecosystem: str, library_prefixes: Sequence[str] = ()) -> OracleChecker:
    return _CHECKERS[ecosystem](library_prefixes)


__all__ = [
    "OracleChecker",
    "OracleParseError",
    "OracleViolation",
    "TestFileOracle",
    "TestOracle",
    "checker_for",
]
