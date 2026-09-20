"""`run_code_reviewer` is one tool with two implementations; the orchestrator is told which."""

from __future__ import annotations

import json

import pytest

from graph import orchestrator_tools as ot
from graph.retriever_choice import CODE_RETRIEVER_ENV, resolve_code_retriever
from graph.subgraphs.fixer_graph import _render_manifest
from models import Blackboard, CodeOccurrence, OccurrenceManifest
from models.migration_executor import ExecutionReport, PatchResult
from system_prompts import orchestrator_system_prompt, orchestrator_system_prompt_for
from utils.budget_tracker import BudgetTracker

from tests.conftest import minimal_migration_spec


def _tool_named(tools, name):
    return next(t for t in tools if t.name == name)


def test_retriever_is_selected_by_env_and_validated(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(CODE_RETRIEVER_ENV, raising=False)
    assert resolve_code_retriever() == "codeql"
    monkeypatch.setenv(CODE_RETRIEVER_ENV, " LLM ")
    assert resolve_code_retriever() == "llm"
    with pytest.raises(ValueError, match="CODE_RETRIEVER"):
        resolve_code_retriever("grep")


def test_tool_description_tells_the_orchestrator_which_reviewer_it_has():
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board)

    codeql = _tool_named(ot.build_orchestrator_tools(board, tracker, retriever="codeql"), "run_code_reviewer")
    llm = _tool_named(ot.build_orchestrator_tools(board, tracker, retriever="llm"), "run_code_reviewer")

    assert "CodeQL" in codeql.description and "Same result on every call" in codeql.description
    assert "ReAct agent" in llm.description
    assert "api_status" in codeql.description and "api_status" in llm.description


def test_codeql_reviewer_is_dispatched_and_errors_become_tool_responses(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), retriever="codeql")
    monkeypatch.setattr(ot, "invoke_codeql_code_reviewer", lambda b: {"status": "ok", "subagent": "codeql-code-reviewer"})
    assert ctx.run_code_reviewer("ignored")["subagent"] == "codeql-code-reviewer"

    def boom(_board):
        raise RuntimeError("codeql is not installed")

    monkeypatch.setattr(ot, "invoke_codeql_code_reviewer", boom)
    response = ctx.run_code_reviewer()
    assert response["status"] == "error" and "codeql is not installed" in response["message"]


def test_llm_reviewer_rows_are_annotated_and_reported_in_the_same_vocabulary(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), retriever="llm")

    def fake_invoke(b, tracker, **_):
        b.manifest = OccurrenceManifest(
            occurrences=[CodeOccurrence(file_path="/tmp/target/a.py", line_start=3, line_end=3,
                                        snippet="np.NaN", package_name="numpy", api_call="np.NaN")],
            search_summary="agent found 1", empty=False, coverage="partial", uncovered_packages=["numpy"],
        )
        return {"status": "ok", "subagent": "code-reviewer-agent", "coverage": "partial",
                "occurrences": 1, "uncovered_packages": ["numpy"]}

    class FakeAnnotation:
        def __init__(self, board):
            board.manifest.occurrences[0].api_status = "removed"
            self.board = board

    monkeypatch.setattr(ot, "invoke_code_reviewer", fake_invoke)
    monkeypatch.setattr(ot, "annotate_blackboard_manifest", lambda b: None)
    response = ctx.run_code_reviewer("look at numpy")

    assert response["subagent"] == "code-reviewer-agent"
    assert response["coverage"] == "partial" and response["uncovered_packages"] == ["numpy"]
    assert set(response) >= {"api_status", "removed_members", "surface_unavailable_packages", "files"}


def test_orchestrator_prompt_carries_the_section_for_the_selected_reviewer():
    codeql = orchestrator_system_prompt_for("codeql")
    llm = orchestrator_system_prompt_for("llm")

    assert codeql.startswith(orchestrator_system_prompt)
    assert "Your code reviewer: a CodeQL scan" in codeql and "Call it once" in codeql
    assert "Your code reviewer: the code-reviewer agent" in llm and "Instructions reach it" in llm
    assert "removed_members" in orchestrator_system_prompt  # the base prompt explains api_status
    with pytest.raises(FileNotFoundError):
        orchestrator_system_prompt_for("grep")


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


def test_only_the_codeql_variant_gets_a_rescan(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)
    for retriever, expects_rescan in (("codeql", True), ("llm", False)):
        monkeypatch.setattr(ot, "rescan_after_apply", lambda b: {"status": "ok", "remaining_removed": 0})
        tools = ot.build_orchestrator_tools(board, BudgetTracker(board), retriever=retriever)
        response = _tool_named(tools, "apply_approved_patches").invoke({})
        assert ("rescan" in response) is expects_rescan, retriever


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


def test_the_reviewers_manifest_is_frozen_at_the_first_apply_for_every_variant(monkeypatch):
    reviewed = OccurrenceManifest(occurrences=[], search_summary="first scan", empty=True)
    board = Blackboard(spec=minimal_migration_spec(), manifest=reviewed)
    monkeypatch.setattr(ot, "apply_proposed_batch", _applied_report)

    ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=None).apply_approved_patches()
    # The LLM orchestrator may call run_code_reviewer again "to verify": that view is post-fix.
    board.manifest = OccurrenceManifest(occurrences=[], search_summary="post-fix agent run", empty=True)

    assert board.reviewed_manifest is reviewed
