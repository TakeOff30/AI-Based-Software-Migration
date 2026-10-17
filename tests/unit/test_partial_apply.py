"""A review that approves some files and sends others back lands the approved files.

On certbot the reviewer approved 4-5 of 6 files in every round and sent one back; under an
all-or-nothing batch nothing was ever applied, so there was no rescan and no test round.
"""

from __future__ import annotations

import json
from pathlib import Path

from graph import utils as gu
from graph.subagents.fixer import build_fixer_task
from models import Blackboard, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReview, PatchReviewItem
from models.testing import TestFailure, TestRunSnapshot
from tests.conftest import minimal_migration_spec
from tools.diff_tools import compute_diff


def _board(tmp_path: Path) -> tuple[Blackboard, Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    good, bad = target / "good.py", target / "bad.py"
    good.write_text("import OpenSSL\n", encoding="utf-8")
    bad.write_text("from OpenSSL import crypto\nx = crypto.X509()\n", encoding="utf-8")
    board = Blackboard(spec=minimal_migration_spec(source_repo_path=source, target_repo_path=target), wave=1)
    patches = [
        ProposedPatch(file_path=str(path), unified_diff=compute_diff(str(path), old, new)["unified_diff"],
                      occurrence_ids=[], rationale="")
        for path, old, new in ((good, "import OpenSSL", "import cryptography"), (bad, "from OpenSSL import crypto\n", "import cryptography\n"))
    ]
    board.proposed = ProposedPatchBatch(wave_id=1, patches=patches)
    board.last_review = PatchReview(
        batch_decision="revise",
        reviewer_summary="bad.py removes an import still in use",
        items=[
            PatchReviewItem(file_path="good.py", decision="approve", scope_ok=True, minimal_ok=True),
            PatchReviewItem(file_path="bad.py", decision="revise", scope_ok=True, minimal_ok=True,
                            revise_instructions="replace crypto.X509 too"),
        ],
    )
    board.fixer_directives = "bad.py: replace crypto.X509 too"
    return board, good, bad


def _failing_tests(board):
    snapshot = TestRunSnapshot(status="failure", passed=False, total_tests=3, failed_tests=1,
                               raw_output_tail="FAILED t::x - NameError",
                               failures=[TestFailure(test_id="t::x", error_type="NameError", error_message="X509",
                                                     traceback="")])
    board.last_test = snapshot
    return snapshot


def test_the_approved_files_land_and_the_rest_waits_for_the_fixer(tmp_path, monkeypatch):
    monkeypatch.setattr(gu, "run_migration_tests", _failing_tests)
    board, good, bad = _board(tmp_path)

    result = gu.apply_approved_part_and_run_tests(board)

    assert good.read_text() == "import cryptography\n"
    assert bad.read_text().startswith("from OpenSSL import crypto")
    assert result["tests_ran"] is True and result["next_action"] == "run_fixer"
    assert [p.file_path for p in board.proposed.patches] == [str(bad)]
    assert "replace crypto.X509 too" in board.fixer_directives and "NameError" in board.fixer_directives


def test_only_the_sent_back_patches_are_carried_into_the_next_round(tmp_path, monkeypatch):
    monkeypatch.setattr(gu, "run_migration_tests", _failing_tests)
    board, _, bad = _board(tmp_path)
    gu.apply_approved_part_and_run_tests(board)

    carried = json.loads(build_fixer_task(board))["carry_over"]

    assert [patch["file_path"] for patch in carried] == [str(bad)]


def test_a_review_that_approves_nothing_applies_nothing(tmp_path):
    board, good, _ = _board(tmp_path)
    board.last_review.items[0].decision = "revise"

    assert gu.apply_approved_part_and_run_tests(board) is None
    assert good.read_text() == "import OpenSSL\n" and len(board.proposed.patches) == 2
