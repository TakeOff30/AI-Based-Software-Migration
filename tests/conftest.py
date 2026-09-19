"""Pytest hooks and shared factories for ``tests/unit``."""

from __future__ import annotations

import os
from pathlib import Path

from models import MigrationSpec, SBOMDiff, TestFailure, ValidationReport


def pytest_configure() -> None:
    # Graph modules build a chat model at import time; unit tests use mocks and
    # never call a provider, but collection still imports those modules.
    os.environ.setdefault("MODEL", "test-model")


def minimal_migration_spec(
    *,
    source_repo_path: Path | None = None,
    target_repo_path: Path | None = None,
    test_command: str = "pytest",
    python_version: str = "3.12",
) -> MigrationSpec:
    """Minimal ``MigrationSpec`` for pipeline-state tests (empty SBOM diff)."""
    return MigrationSpec(
        migration_type="version",
        sbom_diff=SBOMDiff(),
        source_repo_path=source_repo_path or Path("/tmp/source"),
        target_repo_path=target_repo_path or Path("/tmp/target"),
        test_command=test_command,
        python_version=python_version,
    )


def retry_validation_report(
    *,
    iteration: int = 0,
    retry_reason: str = "r",
    raw_output: str = "out",
    failures: list[TestFailure] | None = None,
) -> ValidationReport:
    """A failing validation report with ``next_action='retry'`` (validator contract)."""
    rows = failures or [
        TestFailure(
            error_type="AssertionError",
            error_message="x",
            traceback="",
            suggested_fix=None,
            files_to_inspect=[],
        )
    ]
    return ValidationReport(
        all_passed=False,
        failures=rows,
        total_tests=1,
        passed_tests=0,
        failed_tests=1,
        next_action="retry",
        iteration=iteration,
        retry_reason=retry_reason,
        raw_output=raw_output,
    )
