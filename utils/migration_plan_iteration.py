"""Deterministic MigrationPlan.iteration aligned with validation retry rounds."""

from __future__ import annotations

from models import ValidationReport


def migration_plan_iteration(validation_report: ValidationReport | None) -> int:
    """Logical migration attempt count for the next MigrationPlan.

    First plan (before any ValidationReport): 1.

    After validation, the emitted report carries ``iteration`` 0 on the first
    validation pass; the following migration cycle is attempt 2 — hence ``+ 2``.
    """
    if validation_report is None:
        return 1
    return int(validation_report.iteration) + 2
