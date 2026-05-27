"""Subagent result merging, patch review, and fixer graph wiring."""



import json

from graph.subagents.fixer import apply_fixer_result
from graph.subgraphs.fixer_graph import fixer_migrator_tools
from models import Blackboard, ProposedPatch, ProposedPatchBatch
from tests.conftest import minimal_migration_spec


def test_apply_fixer_result_merges_proposed_batch():
    board = Blackboard(spec=minimal_migration_spec(), wave=1)
    batch = ProposedPatchBatch(
        patches=[
            ProposedPatch(
                file_path="/tmp/target/app.py",
                unified_diff="--- a\n+++ b\n",
                occurrence_ids=["app.py:10"],
                rationale="Update import",
            )
        ],
        wave_id=2,
        fixer_summary="One file",
    )
    apply_fixer_result(board, json.dumps(batch.model_dump(mode="json")))
    assert board.proposed is not None
    assert board.proposed.wave_id == 2
    assert board.wave == 2
    assert len(board.proposed.patches) == 1


def test_fixer_migrator_tools_exclude_web_and_changelog():
    names = {t.name for t in fixer_migrator_tools()}
    assert "read_file" in names
    assert "compute_diff" in names
    assert "web_search" not in names
    assert "fetch_changelog" not in names



import json

from graph.subagents.code_reviewer import apply_code_reviewer_result
from models import Blackboard
from tests.conftest import minimal_migration_spec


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



import json

import pytest

from graph.subagents.patch_reviewer import (
    apply_patch_reviewer_result,
    build_patch_reviewer_task,
    build_trivial_patch_review,
)
from models import (
    Blackboard,
    PatchReview,
    PatchReviewItem,
    ProposedPatch,
    ProposedPatchBatch,
)
from tests.conftest import minimal_migration_spec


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


def test_build_trivial_patch_review_auto_approves_small_batch():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix api",
                )
            ],
        ),
    )
    review = build_trivial_patch_review(board)
    assert review is not None
    assert review.batch_decision == "approve"
    assert review.items[0].decision == "approve"


def test_build_trivial_patch_review_skips_large_batch():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path=f"app/{i}.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=[f"app/{i}.py:1"],
                    rationale="fix",
                )
                for i in range(3)
            ],
        ),
    )
    assert build_trivial_patch_review(board) is None



import warnings

from graph.subgraphs.fixer_graph import build_fixer_graph


def test_build_fixer_graph_no_runnable_config_warnings():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        build_fixer_graph().compile()
    config_warnings = [
        w for w in caught
        if issubclass(w.category, UserWarning)
        and "config" in str(w.message).lower()
        and "RunnableConfig" in str(w.message)
    ]
    assert config_warnings == []
