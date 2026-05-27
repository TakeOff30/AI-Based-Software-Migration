"""Blackboard, orchestrator, patch apply, and migrator batch assembly."""



import pytest
from pydantic import ValidationError

from graph.blackboard_utils import merge_manifest, normalize_occurrence_ids
from models import Blackboard, CodeOccurrence, OccurrenceManifest
from tests.conftest import minimal_migration_spec


def test_occurrence_manifest_complete_requires_empty_uncovered():
    with pytest.raises(ValidationError):
        OccurrenceManifest(
            occurrences=[],
            search_summary="done",
            empty=True,
            coverage="complete",
            uncovered_packages=["pandas"],
        )


def test_normalize_occurrence_ids_assigns_stable_ids():
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path="/app/a.py",
                line_start=10,
                line_end=10,
                snippet="x",
                package_name="pkg",
                api_call="fn",
            )
        ],
        search_summary="s",
        empty=False,
        coverage="partial",
    )
    out = normalize_occurrence_ids(manifest)
    assert out.occurrences[0].id == "/app/a.py:10"


def test_merge_manifest_sets_manifest_and_ids():
    board = Blackboard(spec=minimal_migration_spec())
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path="b.py",
                line_start=1,
                line_end=2,
                snippet="y",
                package_name="numpy",
                api_call="array",
            )
        ],
        search_summary="found",
        empty=False,
        coverage="partial",
        uncovered_packages=["scipy"],
    )
    merge_manifest(board, manifest)
    assert board.manifest is not None
    assert board.manifest.occurrences[0].id == "b.py:1"
    assert board.manifest.uncovered_packages == ["scipy"]



import json

from langchain_core.messages import AIMessage, ToolMessage

from graph.blackboard_sync import sync_blackboard_from_messages
from graph.subagents.fixer import FIXER_AGENT_NAME
from graph.subagents.patch_reviewer import PATCH_REVIEWER_AGENT_NAME
from models import Blackboard, ProposedPatch, ProposedPatchBatch
from tests.conftest import minimal_migration_spec


def test_sync_merges_fixer_and_patch_reviewer_task_results():
    board = Blackboard(spec=minimal_migration_spec())
    batch = ProposedPatchBatch(
        patches=[
            ProposedPatch(
                file_path="/tmp/t.py",
                unified_diff="---\n+++",
                occurrence_ids=["t.py:1"],
                rationale="fix",
            )
        ],
        wave_id=1,
    )
    review_payload = {
        "items": [],
        "batch_decision": "approve",
        "reviewer_summary": "ok",
    }
    messages = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "task",
                    "id": "tc-fix",
                    "args": {"subagent_type": FIXER_AGENT_NAME, "description": "fix"},
                },
                {
                    "name": "task",
                    "id": "tc-rev",
                    "args": {"subagent_type": PATCH_REVIEWER_AGENT_NAME, "description": "review"},
                },
            ],
        ),
        ToolMessage(
            content=json.dumps(batch.model_dump(mode="json")),
            tool_call_id="tc-fix",
            name="task",
        ),
        ToolMessage(
            content=json.dumps(review_payload),
            tool_call_id="tc-rev",
            name="task",
        ),
    ]
    sync_blackboard_from_messages(board, messages)
    assert board.proposed is not None
    assert board.proposed.wave_id == 1
    assert board.last_review is not None
    assert board.last_review.batch_decision == "approve"
    assert board.reviewer_rounds == 1



from graph.deep_orchestrator import derive_migration_outcome
from models import (
    Blackboard,
    PatchReview,
    ProposedPatchBatch,
)
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec


def test_derive_migration_outcome_success():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(patches=[], wave_id=1),
        last_review=PatchReview(
            items=[],
            batch_decision="approve",
            reviewer_summary="ok",
        ),
        last_test=TestRunSnapshot(status="success", passed=True),
    )
    outcome = derive_migration_outcome(board)
    assert outcome.status == "success"
    assert outcome.tests_passed is True


def test_derive_migration_outcome_abort_on_failed_tests():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_test=TestRunSnapshot(status="failure", passed=False, failed_tests=2),
    )
    outcome = derive_migration_outcome(board)
    assert outcome.status == "abort"
    assert outcome.tests_passed is False


def test_derive_migration_outcome_success_when_review_bypassed_and_tests_pass():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(patches=[], wave_id=1),
        last_review=PatchReview(
            items=[],
            batch_decision="revise",
            reviewer_summary="still revising",
        ),
        last_test=TestRunSnapshot(status="success", passed=True),
        review_bypassed=True,
    )
    outcome = derive_migration_outcome(board)
    assert outcome.status == "success"
    assert outcome.tests_passed is True




from graph.orchestrator_tools import OrchestratorToolContext
from models import Blackboard, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetTracker


def test_apply_approved_patches_sets_fixer_directives_on_failure(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    board = Blackboard(
        spec=minimal_migration_spec(
            source_repo_path=tmp_path / "source",
            target_repo_path=target,
        ),
        proposed=ProposedPatchBatch(
            patches=[
                ProposedPatch(
                    file_path=str(app_py),
                    unified_diff="not a valid diff",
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
            batch_decision="approve",
            reviewer_summary="ok",
        ),
    )
    tracker = BudgetTracker(board)
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    result = ctx.apply_approved_patches()
    assert result["status"] == "ok"
    assert result["failed"] == 1
    assert result["applied"] == 0
    assert len(result["errors"]) == 1
    assert board.fixer_directives
    assert "Patch apply failed" in board.fixer_directives



from graph.utils import (
    build_test_run_snapshot,
    format_test_failures_as_directives,
    run_budget_exhaustion_fallback,
)
from models import Blackboard, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec
from tools.diff_tools import compute_diff
from utils.budget_tracker import BudgetLimits, BudgetTracker


def test_build_test_run_snapshot_passing_pytest_output():
    result = {
        "status": "success",
        "passed": True,
        "raw_output": "===== 3 passed in 1.2s =====",
        "timed_out": False,
    }
    snap = build_test_run_snapshot(result)
    assert snap.passed is True
    assert snap.status == "success"


def test_format_test_failures_as_directives_includes_tail():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": "FAILED test_foo.py::test_bar - AssertionError: x",
            "timed_out": False,
        }
    )
    text = format_test_failures_as_directives(snap)
    assert "FAILED" in text or "failed" in text.lower()


def test_run_budget_exhaustion_fallback_applies_and_runs_tests(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    diff_result = compute_diff(
        str(app_py),
        original_content="a = 1\n",
        modified_content="a = 2\n",
    )
    board = Blackboard(
        spec=minimal_migration_spec(
            source_repo_path=tmp_path / "source",
            target_repo_path=target,
        ),
        proposed=ProposedPatchBatch(
            patches=[
                ProposedPatch(
                    file_path=str(app_py),
                    unified_diff=diff_result["unified_diff"],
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
                    decision="revise",
                    scope_ok=True,
                    minimal_ok=True,
                    revise_instructions="nit",
                )
            ],
            batch_decision="revise",
            reviewer_summary="please tweak",
        ),
        fixer_iterations=5,
    )
    tracker = BudgetTracker(board, BudgetLimits(fixer_iterations_limit=5))

    monkeypatch.setattr(
        "graph.utils.run_migration_tests",
        lambda b: TestRunSnapshot(status="success", passed=True, total_tests=1, passed_tests=1),
    )

    assert run_budget_exhaustion_fallback(board, tracker) is True
    assert board.review_bypassed is True
    assert "a = 2" in app_py.read_text(encoding="utf-8")


def test_run_budget_exhaustion_fallback_skips_when_budget_remaining(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    board = Blackboard(
        spec=minimal_migration_spec(target_repo_path=target),
        proposed=ProposedPatchBatch(patches=[], wave_id=1),
        last_review=PatchReview(
            items=[],
            batch_decision="revise",
            reviewer_summary="revise",
        ),
        fixer_iterations=1,
    )
    tracker = BudgetTracker(board, BudgetLimits(fixer_iterations_limit=5))
    assert run_budget_exhaustion_fallback(board, tracker) is False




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
    diff_result = compute_diff(
        str(app_py),
        original_content="a = 1\n",
        modified_content="a = 2\n",
    )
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


def test_apply_proposed_batch_allow_revise(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    diff_result = compute_diff(
        str(app_py),
        original_content="a = 1\n",
        modified_content="a = 2\n",
    )
    board = _board_with_patch(target, diff_result["unified_diff"], decision="revise")
    report = apply_proposed_batch(board, allow_revise=True)
    assert report.results[0].status == "applied"
    assert "a = 2" in app_py.read_text(encoding="utf-8")


def test_apply_proposed_batch_applies_test_file(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    test_py = target / "test_model.py"
    test_py.write_text("from numpy import NaN\n", encoding="utf-8")
    diff_result = compute_diff(
        str(test_py),
        original_content="from numpy import NaN\n",
        modified_content="from numpy import nan\n",
    )
    board = _board_with_patch(target, diff_result["unified_diff"])
    board.proposed.patches[0].file_path = str(test_py)
    board.last_review.items[0].file_path = str(test_py)
    report = apply_proposed_batch(board)
    assert report.results[0].status == "applied"
    assert "from numpy import nan" in test_py.read_text(encoding="utf-8")




from pathlib import Path

from graph.migrator_findings import build_proposed_patch_batch


def _findings(file_path: str, unified_diff: str) -> dict:
    return {
        "essential_tool_outputs": [
            {
                "name": "compute_diff",
                "content": {
                    "status": "success",
                    "file_path": file_path,
                    "has_changes": True,
                    "unified_diff": unified_diff,
                },
            }
        ]
    }


def test_build_proposed_patch_batch_preserves_unified_diff_verbatim():
    regex_line = "-    url(r'^swagger(?P<format>\\.json|\\.yaml)$', schema_view.without_ui(cache_timeout=0),\n"
    unified_diff = (
        "--- a/config/urls.py\n"
        "+++ b/config/urls.py\n"
        "@@ -1,3 +1,3 @@\n"
        "-from django.conf.urls import url\n"
        "+from django.urls import re_path\n"
        "@@ -10,3 +10,3 @@\n"
        f"{regex_line}"
        "+    re_path(r'^swagger(?P<format>\\.json|\\.yaml)$', schema_view.without_ui(cache_timeout=0),\n"
    )
    findings = _findings("workspace/repos/target/app/config/urls.py", unified_diff)
    manifest = {
        "occurrences": [
            {
                "file_path": "config/urls.py",
                "line_start": 6,
                "line_end": 6,
                "snippet": "from django.conf.urls import url",
                "package_name": "django",
                "api_call": "django.conf.urls.url",
                "id": "config/urls.py:6",
            }
        ],
        "search_summary": "found",
        "empty": False,
        "coverage": "complete",
        "uncovered_packages": [],
    }
    batch = build_proposed_patch_batch(
        findings,
        wave_id=2,
        occurrence_manifest=manifest,
        prior_proposed=None,
    )
    assert len(batch.patches) == 1
    assert batch.patches[0].unified_diff == unified_diff
    assert batch.patches[0].occurrence_ids == ["config/urls.py:6"]
    assert batch.wave_id == 2
    assert batch.fixer_summary == "Migrated 1 file(s)"


def test_build_proposed_patch_batch_deduplicates_full_file_diffs_by_last():
    findings = {
        "essential_tool_outputs": [
            {
                "name": "compute_diff",
                "content": {
                    "status": "success",
                    "file_path": "app.py",
                    "has_changes": True,
                    "unified_diff": "--- a/app.py\n+++ b/app.py\n-old\n+older\n",
                },
            },
            {
                "name": "compute_diff",
                "content": {
                    "status": "success",
                    "file_path": "app.py",
                    "has_changes": True,
                    "unified_diff": "--- a/app.py\n+++ b/app.py\n-old\n+newest\n",
                },
            },
        ]
    }
    batch = build_proposed_patch_batch(findings, wave_id=1)
    assert len(batch.patches) == 1
    assert "+newest" in batch.patches[0].unified_diff


def test_build_proposed_patch_batch_empty_when_no_changes():
    findings = {
        "essential_tool_outputs": [
            {
                "name": "compute_diff",
                "content": {
                    "status": "success",
                    "file_path": "app.py",
                    "has_changes": False,
                    "unified_diff": "",
                },
            }
        ]
    }
    batch = build_proposed_patch_batch(findings, wave_id=1)
    assert batch.patches == []
    assert batch.fixer_summary is None


def test_build_proposed_patch_batch_merges_partial_edits(tmp_path: Path):
    path = tmp_path / "validator.py"
    path.write_text(
        "import pandas as pd\n\n"
        "def df_iterator():\n"
        "    return pd.read_csv('f', on_bad_lines='ignore')\n",
        encoding="utf-8",
    )
    edit = {
        "status": "success",
        "file_path": str(path),
        "old_string": "on_bad_lines='ignore'",
        "new_string": "on_bad_lines='skip'",
        "has_changes": True,
    }
    findings = {
        "essential_tool_outputs": [
            {"name": "compute_diff", "content": dict(edit)},
            {"name": "compute_diff", "content": dict(edit)},
        ]
    }
    batch = build_proposed_patch_batch(findings, wave_id=1)
    assert len(batch.patches) == 1
    assert "-                         on_bad_lines='ignore'" in batch.patches[0].unified_diff or "-    return pd.read_csv('f', on_bad_lines='ignore')" in batch.patches[0].unified_diff
    assert "skip" in batch.patches[0].unified_diff


def test_build_proposed_patch_batch_carries_forward_api_mappings():
    findings = _findings("app.py", "--- a/app.py\n+++ b/app.py\n-x\n+y\n")
    prior = {
        "patches": [],
        "wave_id": 1,
        "api_mappings": {"old.api": "new.api"},
    }
    batch = build_proposed_patch_batch(findings, wave_id=2, prior_proposed=prior)
    assert batch.api_mappings == {"old.api": "new.api"}
