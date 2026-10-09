"""The apply step lets test edits through only under the run's test-edit policy and oracle check."""

from __future__ import annotations

from pathlib import Path

import pytest

import graph.utils as gu
from models import Blackboard, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec
from tools.diff_tools import compute_diff
from utils.budget_tracker import BudgetLimits, BudgetTracker

ORIGINAL_TEST = (
    "from myapp import app\n\n"
    "def test_create_item():\n"
    "    client = app.test_client()\n"
    "    r = client.post('/items', json={'a': 1})\n"
    "    assert r.get_json() == {'a': 1}\n"
)
HARNESS_EDIT = ORIGINAL_TEST.replace(
    "from myapp import app", "from django.test import Client"
).replace("app.test_client()", "Client()").replace("r.get_json()", "r.json()")
ORACLE_EDIT = HARNESS_EDIT.replace("== {'a': 1}", "== {'a': 2}")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        (root / "tests").mkdir(parents=True)
        (root / "app.py").write_text("a = 1\n", encoding="utf-8")
        (root / "tests" / "test_app.py").write_text(ORIGINAL_TEST, encoding="utf-8")
    return source, target


def _patch(path: Path, new_content: str) -> ProposedPatch:
    diff = compute_diff(str(path), original_content=path.read_text(encoding="utf-8"), modified_content=new_content)
    return ProposedPatch(file_path=str(path), unified_diff=diff["unified_diff"], occurrence_ids=[], rationale="t")


def _board(repo: tuple[Path, Path], policy: str, *contents: tuple[str, str], decision: str = "approve") -> Blackboard:
    source, target = repo
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(
        update={"test_edit_policy": policy}
    )
    patches = [_patch(target / rel, content) for rel, content in contents]
    return Blackboard(
        spec=spec,
        proposed=ProposedPatchBatch(patches=patches, wave_id=1),
        last_review=PatchReview(
            items=[
                PatchReviewItem(file_path=p.file_path, decision=decision, scope_ok=True, minimal_ok=True,
                                revise_instructions="nit" if decision == "revise" else None)
                for p in patches
            ],
            batch_decision=decision,
            reviewer_summary="ok",
        ),
    )


def _test_file(repo: tuple[Path, Path]) -> str:
    return (repo[1] / "tests" / "test_app.py").read_text(encoding="utf-8")


def test_forbid_refuses_test_patch_and_applies_production_patch(repo):
    board = _board(repo, "forbid", ("app.py", "a = 2\n"), ("tests/test_app.py", HARNESS_EDIT))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["applied", "rejected"]
    assert (repo[1] / "app.py").read_text(encoding="utf-8") == "a = 2\n"
    assert _test_file(repo) == ORIGINAL_TEST
    [record] = board.test_edit_log
    assert (record.verdict, record.wave, record.file_path) == ("forbidden", 1, "tests/test_app.py")


def test_harness_only_accepts_harness_edit(repo):
    board = _board(repo, "harness_only", ("tests/test_app.py", HARNESS_EDIT))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["applied"]
    assert _test_file(repo) == HARNESS_EDIT
    [record] = board.test_edit_log
    assert record.verdict == "accepted" and record.reasons == []
    assert "Client()" in record.diff


def test_harness_only_reverts_oracle_edit_and_records_reason(repo):
    board = _board(repo, "harness_only", ("app.py", "a = 2\n"), ("tests/test_app.py", ORACLE_EDIT))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["applied", "rejected"]
    assert _test_file(repo) == ORIGINAL_TEST
    [record] = board.test_edit_log
    assert record.verdict == "rejected"
    assert record.reasons == ["assert_changed"]
    assert "{'a': 1}" in report.results[1].error


def test_revert_restores_pre_apply_content_not_the_original(repo):
    test_file = repo[1] / "tests" / "test_app.py"
    test_file.write_text(HARNESS_EDIT, encoding="utf-8")
    board = _board(repo, "harness_only", ("tests/test_app.py", ORACLE_EDIT))

    gu.apply_proposed_batch(board)

    assert _test_file(repo) == HARNESS_EDIT


def test_rejection_reaches_fixer_directives_and_tests_still_run(repo, monkeypatch):
    board = _board(repo, "harness_only", ("app.py", "a = 2\n"), ("tests/test_app.py", ORACLE_EDIT))
    ran = []

    def passing_tests(b):
        ran.append(_test_file(repo))
        b.last_test = TestRunSnapshot(status="success", passed=True)
        return b.last_test

    monkeypatch.setattr(gu, "run_migration_tests", passing_tests)

    response = gu.apply_approved_batch_and_run_tests(board)

    assert ran == [ORIGINAL_TEST]
    assert response["tests_ran"] is True
    assert response["apply"]["rejected"] == 1
    assert response["next_action"] == "run_fixer"
    assert response["oracle_check"]["rejected"][0]["file_path"].endswith("tests/test_app.py")
    assert "Oracle check" in board.fixer_directives
    assert "assert_changed" in board.fixer_directives


def test_budget_fallback_cannot_bypass_the_gate(repo, monkeypatch):
    board = _board(repo, "forbid", ("tests/test_app.py", ORACLE_EDIT), decision="revise")
    board.fixer_iterations = 5
    monkeypatch.setattr(gu, "run_migration_tests", lambda b: TestRunSnapshot(status="success", passed=True))

    gu.run_budget_exhaustion_fallback(board, BudgetTracker(board, BudgetLimits(fixer_iterations_limit=5)))

    assert _test_file(repo) == ORIGINAL_TEST
    assert [r.verdict for r in board.test_edit_log] == ["forbidden"]


def test_harness_only_refuses_test_data_files(repo):
    data = repo[1] / "tests" / "expected.json"
    data.write_text('{"a": 1}\n', encoding="utf-8")
    board = _board(repo, "harness_only", ("tests/expected.json", '{"a": 2}\n'))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["rejected"]
    assert data.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert [r.verdict for r in board.test_edit_log] == ["forbidden"]
