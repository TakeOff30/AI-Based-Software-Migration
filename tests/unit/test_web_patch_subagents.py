import json

import pytest

from graph.subagents.patch_reviewer import (
    apply_patch_reviewer_result,
    build_patch_reviewer_task,
)
from graph.subagents.web_search import apply_web_search_result, build_web_search_task
from models import (
    ApiMigrationNote,
    Blackboard,
    OccurrenceManifest,
    PatchReview,
    PatchReviewItem,
    ProposedPatch,
    ProposedPatchBatch,
    ResearchDigest,
)
from tests.conftest import minimal_migration_spec


def test_apply_web_search_result_appends_deduped_knowledge():
    board = Blackboard(spec=minimal_migration_spec())
    note = ApiMigrationNote(
        package_name="pandas",
        breaking_change="DataFrame.append removed",
        source="changelog",
    )
    digest = ResearchDigest(notes=[note], summary="pandas 2.0 migration")
    apply_web_search_result(board, json.dumps(digest.model_dump(mode="json")))
    apply_web_search_result(board, json.dumps(digest.model_dump(mode="json")))
    assert len(board.knowledge) == 1
    assert board.knowledge[0].package_name == "pandas"


def test_apply_patch_reviewer_revise_sets_fixer_directives():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix api",
                )
            ],
        ),
    )
    review = PatchReview(
        items=[
            PatchReviewItem(
                file_path="app/x.py",
                decision="revise",
                scope_ok=False,
                minimal_ok=True,
                revise_instructions="Remove unrelated import churn",
            )
        ],
        batch_decision="revise",
        reviewer_summary="Patch touches unrelated lines",
    )
    apply_patch_reviewer_result(board, json.dumps(review.model_dump(mode="json")))
    assert board.last_review is not None
    assert board.reviewer_rounds == 1
    assert board.fixer_directives is not None
    assert "unrelated import" in board.fixer_directives


def test_build_patch_reviewer_task_requires_proposed():
    board = Blackboard(spec=minimal_migration_spec())
    with pytest.raises(ValueError, match="proposed"):
        build_patch_reviewer_task(board)


def test_build_web_search_task_includes_uncovered_packages():
    board = Blackboard(
        spec=minimal_migration_spec(),
        manifest=OccurrenceManifest(
            occurrences=[],
            search_summary="s",
            empty=True,
            coverage="partial",
            uncovered_packages=["django"],
        ),
    )
    task = build_web_search_task(board)
    assert "django" in task
