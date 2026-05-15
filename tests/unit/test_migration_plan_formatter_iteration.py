"""Deterministic ``MigrationPlan.iteration`` after formatter coercion."""

from pathlib import Path

import pytest

from graph import code_migrator_node as cmn
from models import FilePatch, MigrationPlan, MigrationSpec, SBOMDiff, ValidationReport
from models.migration_validator.test_failure import TestFailure as FailureRecord
from models.pipeline_state import PipelineState


def _spec() -> MigrationSpec:
    return MigrationSpec(
        migration_type="version",
        sbom_diff=SBOMDiff(),
        source_repo_path=Path("/tmp/s"),
        target_repo_path=Path("/tmp/t"),
        test_command="pytest",
        python_version="3.12",
    )


def _dummy_plan(iteration: int = 99) -> MigrationPlan:
    return MigrationPlan(
        patches=[
            FilePatch(
                file_path="/tmp/t/x.py",
                unified_diff="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n",
                occurrences_addressed=[],
                rationale="r",
            )
        ],
        iteration=iteration,
        api_mappings={},
    )


@pytest.mark.parametrize(("vr_iter", "expect"), [(None, 1), (2, 4)])
def test_formatter_overwrites_iteration(
    monkeypatch: pytest.MonkeyPatch, vr_iter: int | None, expect: int
) -> None:
    monkeypatch.setattr(
        cmn,
        "coerce_structured_output",
        lambda **_k: _dummy_plan(iteration=777),
    )

    vr = None
    if vr_iter is not None:
        vr = ValidationReport(
            all_passed=False,
            failures=[
                FailureRecord(
                    error_type="E",
                    error_message="m",
                    traceback="",
                    suggested_fix=None,
                    files_to_inspect=[],
                )
            ],
            total_tests=1,
            passed_tests=0,
            failed_tests=1,
            next_action="retry",
            iteration=vr_iter,
            retry_reason="r",
            raw_output="raw",
        )

    state = PipelineState(
        migration_spec=_spec(),
        migrator_findings={},
        validation_report=vr,
    )
    out = cmn.migration_plan_formatter_node(state)
    plan = out["migration_plan"]
    assert plan.iteration == expect
