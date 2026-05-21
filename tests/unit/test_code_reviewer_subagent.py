import json

from graph.subagents.code_reviewer import (
    apply_code_reviewer_result,
    build_code_reviewer_task,
)
from models import Blackboard, OccurrenceManifest, SBOMDiff, VersionChange
from tests.conftest import minimal_migration_spec


def test_build_code_reviewer_task_includes_changed_packages_and_prior_gaps():
    spec = minimal_migration_spec().model_copy(
        update={
            "sbom_diff": SBOMDiff(
                upgraded={"pandas": VersionChange(from_version="1.0", to_version="2.0")}
            )
        }
    )
    board = Blackboard(
        spec=spec,
        manifest=OccurrenceManifest(
            occurrences=[],
            search_summary="partial",
            empty=True,
            coverage="partial",
            uncovered_packages=["numpy"],
        ),
    )
    task = build_code_reviewer_task(board, orchestrator_hints="Check src/ only")
    assert "numpy" in task
    assert "pandas" in task
    assert "Check src/" in task
    assert "orchestrator_scoping_hints" in task


def test_apply_code_reviewer_result_merges_manifest_with_normalized_ids():
    board = Blackboard(spec=minimal_migration_spec())
    payload = {
        "occurrences": [
            {
                "file_path": "app/models.py",
                "line_start": 4,
                "line_end": 4,
                "snippet": "pd.read_csv(path)",
                "package_name": "pandas",
                "api_call": "read_csv",
            }
        ],
        "search_summary": "Found pandas usage in app/models.py",
        "empty": False,
        "coverage": "partial",
        "uncovered_packages": ["numpy"],
    }
    apply_code_reviewer_result(board, json.dumps(payload))
    assert board.manifest is not None
    assert board.manifest.occurrences[0].id == "app/models.py:4"
    assert board.manifest.uncovered_packages == ["numpy"]
