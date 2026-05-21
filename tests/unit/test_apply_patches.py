"""Deterministic patch apply via ``graph.utils.apply_proposed_batch``."""

from pathlib import Path

import pytest

from graph.utils import apply_proposed_batch
from models import Blackboard, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from tests.conftest import minimal_migration_spec
from tools.diff_tools import compute_diff


def _board_with_patch(target: Path, unified_diff: str, *, decision: str = "approve") -> Blackboard:
    app_py = target / "app.py"
    return Blackboard(
        spec=minimal_migration_spec(
            source_repo_path=target.parent / "source",
            target_repo_path=target,
        ),
        proposed=ProposedPatchBatch(
            patches=[
                ProposedPatch(
                    file_path=str(app_py),
                    unified_diff=unified_diff,
                    occurrence_ids=["app.py:1"],
                    rationale="test",
                )
            ],
            wave_id=1,
        ),
        last_review=PatchReview(
            items=[
                PatchReviewItem(
                    file_path=str(app_py),
                    decision="approve",
                    scope_ok=True,
                    minimal_ok=True,
                )
            ],
            batch_decision=decision,  # type: ignore[arg-type]
            reviewer_summary="ok",
        ),
    )


def test_apply_proposed_batch_writes_file(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    diff_result = compute_diff("a = 1\n", "a = 2\n", str(app_py))
    assert diff_result.get("unified_diff")
    board = _board_with_patch(target, diff_result["unified_diff"])
    report = apply_proposed_batch(board)
    assert report.results[0].status == "applied"
    assert "a = 2" in app_py.read_text(encoding="utf-8")


def test_apply_proposed_batch_requires_approval(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    board = _board_with_patch(target, "---\n+++", decision="revise")
    with pytest.raises(ValueError, match="approval"):
        apply_proposed_batch(board)
