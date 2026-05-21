"""Pytest hooks and shared factories for ``tests/unit``."""

from __future__ import annotations

import os
from pathlib import Path

from models import MigrationSpec, SBOMDiff


def pytest_configure() -> None:
    os.environ.setdefault("MODEL", "test-model")


def minimal_migration_spec(
    *,
    source_repo_path: Path | None = None,
    target_repo_path: Path | None = None,
    test_command: str = "pytest",
    python_version: str = "3.12",
) -> MigrationSpec:
    return MigrationSpec(
        migration_type="version",
        sbom_diff=SBOMDiff(),
        source_repo_path=source_repo_path or Path("/tmp/source"),
        target_repo_path=target_repo_path or Path("/tmp/target"),
        test_command=test_command,
        python_version=python_version,
    )
