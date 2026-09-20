"""`run_code_reviewer` is the CodeQL scan: what it tells the orchestrator and the fixer."""

from __future__ import annotations

import pytest

from graph import orchestrator_tools as ot
from graph.subgraphs.fixer_graph import _render_manifest
from models import Blackboard, CodeOccurrence, OccurrenceManifest
from models.migration_executor import ExecutionReport, PatchResult
from system_prompts import orchestrator_system_prompt
from utils.budget_tracker import BudgetTracker

from tests.conftest import minimal_migration_spec


def _tool_named(tools, name):
    return next(t for t in tools if t.name == name)


def test_tool_description_tells_the_orchestrator_the_scan_is_deterministic():
    board = Blackboard(spec=minimal_migration_spec())
    tool = _tool_named(ot.build_orchestrator_tools(board, BudgetTracker(board)), "run_code_reviewer")

    assert "CodeQL" in tool.description and "Same result on every call" in tool.description
    assert "api_status" in tool.description


def test_the_scan_is_dispatched_and_errors_become_tool_responses(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board))
    monkeypatch.setattr(ot, "invoke_codeql_code_reviewer", lambda b: {"status": "ok", "subagent": "codeql-code-reviewer"})
    assert ctx.run_code_reviewer("ignored")["subagent"] == "codeql-code-reviewer"

    def boom(_board):
        raise RuntimeError("codeql is not installed")

    monkeypatch.setattr(ot, "invoke_codeql_code_reviewer", boom)
    response = ctx.run_code_reviewer()
    assert response["status"] == "error" and "codeql is not installed" in response["message"]


def test_orchestrator_prompt_describes_the_scan_and_the_status_vocabulary():
    assert "Your code reviewer: a CodeQL scan" in orchestrator_system_prompt
    assert "Call it once" in orchestrator_system_prompt
    assert "removed_members" in orchestrator_system_prompt
    assert "rescan.remaining_removed" in orchestrator_system_prompt


def test_fixer_sees_the_manifest_folded_per_member_with_status_and_hints():
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(file_path="/tmp/target/pkg/mod.py", line_start=5, line_end=5,
                           snippet="from numpy import NaN", package_name="numpy", api_call="NaN",
                           api_status="removed"),
            CodeOccurrence(file_path="/tmp/target/pkg/mod.py", line_start=9, line_end=9,
                           snippet="x = np.ndarray", package_name="numpy", api_call="ndarray",
                           api_status="kept"),
        ],
        search_summary="scan.", empty=False,
    )
    state = {
        "migration_spec": {"target_repo_path": "/tmp/target"},
        "occurrence_manifest": manifest.model_dump(mode="json"),
        "fixer_directives": "AttributeError: module 'numpy' has no attribute 'NaN'",
        "last_test": None,
    }

    text = _render_manifest(state)

    assert "## pkg/mod.py  (/tmp/target/pkg/mod.py)" in text
    assert "removed*  numpy.NaN      L5  from numpy import NaN" in text
    assert "kept      numpy.ndarray  L9  x = np.ndarray" in text
    assert '"occurrences"' not in text


def _applied_report(*_a, **_k):
    return ExecutionReport(results=[PatchResult(file_path="app.py", status="applied")], iteration=1)


def test_successful_apply_rescans_with_codeql_and_sets_directives_for_remaining_removed(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)
    rescans = []

    def fake_rescan(b):
        rescans.append(b)
        return {"status": "ok", "remaining_removed": 1, "removed_members": ["collections.Mapping  app.py:6"]}

    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=fake_rescan)
    response = ctx.apply_approved_patches()

    assert rescans == [board]
    assert response["rescan"]["remaining_removed"] == 1
    assert board.remaining_removed == 1
    assert board.fixer_directives.startswith("1 removed member(s) still used after apply")
    assert "collections.Mapping  app.py:6" in board.fixer_directives


def test_rescan_with_nothing_left_leaves_directives_alone_and_failures_do_not_break_apply(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)

    ctx = ot.OrchestratorToolContext(
        board=board, tracker=BudgetTracker(board),
        rescan=lambda b: {"status": "ok", "remaining_removed": 0, "removed_members": []},
    )
    assert ctx.apply_approved_patches()["rescan"]["remaining_removed"] == 0
    assert board.fixer_directives is None

    def boom(_b):
        raise RuntimeError("codeql database creation failed")

    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=boom)
    response = ctx.apply_approved_patches()
    assert response["status"] == "ok" and response["applied"] == 1
    assert response["rescan"] == {"status": "error", "message": "codeql database creation failed"}


def test_the_reviewers_manifest_survives_the_rescan_for_metrics(monkeypatch):
    reviewed = OccurrenceManifest(
        occurrences=[CodeOccurrence(file_path="/repo/app.py", line_start=5, line_end=5, snippet="x",
                                    package_name="python", api_call="Callable",
                                    api_path="collections.Callable", api_status="removed")],
        search_summary="scan", empty=False,
    )
    board = Blackboard(spec=minimal_migration_spec(), manifest=reviewed)
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)
    after = OccurrenceManifest(occurrences=[], search_summary="rescan", empty=True)

    def rescan(b):
        b.manifest = after
        return {"status": "ok", "remaining_removed": 0, "removed_members": []}

    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=rescan)
    ctx.apply_approved_patches()
    ctx.apply_approved_patches()  # a second wave must not overwrite the reviewer's copy

    assert board.manifest is after and board.reviewed_manifest is reviewed
    assert board.remaining_removed == 0


def test_the_reviewers_manifest_is_frozen_at_the_first_apply_even_without_a_rescan(monkeypatch):
    reviewed = OccurrenceManifest(occurrences=[], search_summary="first scan", empty=True)
    board = Blackboard(spec=minimal_migration_spec(), manifest=reviewed)
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)

    ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=None).apply_approved_patches()
    # Any later manifest describes the patched tree, so metrics must keep this one.
    board.manifest = OccurrenceManifest(occurrences=[], search_summary="post-fix scan", empty=True)

    assert board.reviewed_manifest is reviewed


def test_the_builder_wires_the_rescan(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)
    monkeypatch.setattr(ot, "rescan_after_apply", lambda b: {"status": "ok", "remaining_removed": 0})

    tools = ot.build_orchestrator_tools(board, BudgetTracker(board))
    response = _tool_named(tools, "apply_approved_patches").invoke({})

    assert response["rescan"]["remaining_removed"] == 0
