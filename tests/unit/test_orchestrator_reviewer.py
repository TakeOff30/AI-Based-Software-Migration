"""`run_code_reviewer` is the CodeQL scan: what it tells the orchestrator and the fixer."""

from __future__ import annotations

import pytest

from graph import orchestrator_tools as ot
from graph import utils as gu
from graph.subgraphs.fixer_graph import _render_manifest
from models import Blackboard, CodeOccurrence, OccurrenceManifest, ProposedPatch, ProposedPatchBatch
from models.migration_executor import ExecutionReport, PatchResult
from models.testing import TestRunSnapshot
from system_prompts import orchestrator_system_prompt
from utils.budget_tracker import BudgetExceeded, BudgetTracker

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


def _numpy_manifest_state(**extra) -> dict:
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(file_path="/tmp/target/pkg/mod.py", line_start=5, line_end=5,
                           snippet="x = numpy.NaN", package_name="numpy", api_call="NaN",
                           api_status="kept"),
        ],
        search_summary="scan.", empty=False,
    )
    return {
        "migration_spec": {"target_repo_path": "/tmp/target"},
        "occurrence_manifest": manifest.model_dump(mode="json"),
        **extra,
    }


def test_fixer_hints_come_from_the_failing_baseline_before_any_patch_was_tested():
    baseline = {"passed": False, "output_tail": "AttributeError: module 'numpy' has no attribute 'NaN'"}

    text = _render_manifest(_numpy_manifest_state(baseline=baseline, last_test=None))

    assert "kept*     numpy.NaN" in text


def test_fixer_hints_follow_last_test_once_a_patch_was_tested():
    baseline = {"passed": False, "output_tail": "AttributeError: module 'numpy' has no attribute 'NaN'"}
    last_test = {"passed": False, "output_tail": "ImportError: cannot import name 'thing'"}

    text = _render_manifest(_numpy_manifest_state(baseline=baseline, last_test=last_test))

    assert "kept*" not in text


def test_fixer_prompt_describes_the_instructions_and_the_baseline():
    from system_prompts import fixer_migrator_system_prompt

    assert "orchestrator_instructions" in fixer_migrator_system_prompt
    assert "`baseline`" in fixer_migrator_system_prompt


def _applied_report(*_a, **_k):
    return ExecutionReport(results=[PatchResult(file_path="app.py", status="applied")], iteration=1)


def _passing_tests(*_a, **_k):
    return TestRunSnapshot(status="success", passed=True)


def _apply_and_test(board, rescan, monkeypatch):
    """Drive the post-review validation with apply and tests stubbed out."""
    monkeypatch.setattr(gu, "apply_proposed_batch", _applied_report)
    monkeypatch.setattr(gu, "run_migration_tests", _passing_tests)
    return gu.apply_approved_batch_and_run_tests(board, rescan)


def test_the_rescan_runs_after_apply_and_names_the_removed_members_still_used(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    rescans = []

    def fake_rescan(b):
        rescans.append(b)
        return {"status": "ok", "remaining_removed": 1, "removed_members": ["collections.Mapping  app.py:6"]}

    response = _apply_and_test(board, fake_rescan, monkeypatch)

    assert rescans == [board]
    assert response["rescan"]["remaining_removed"] == 1
    assert board.remaining_removed == 1
    assert board.fixer_directives.startswith("1 removed member(s) still used after apply")
    assert "collections.Mapping  app.py:6" in board.fixer_directives
    # Passing tests are not the end when the scan still sees a removed member.
    assert response["passed"] is True and response["next_action"] == "run_fixer"


def test_nothing_left_leaves_directives_alone_and_a_failing_rescan_does_not_fail_the_apply(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())

    response = _apply_and_test(
        board, lambda b: {"status": "ok", "remaining_removed": 0, "removed_members": []}, monkeypatch
    )
    assert response["rescan"]["remaining_removed"] == 0
    assert board.fixer_directives is None
    assert response["next_action"] != "run_fixer"

    def boom(_b):
        raise RuntimeError("codeql database creation failed")

    response = _apply_and_test(board, boom, monkeypatch)
    assert response["status"] == "ok" and response["apply"]["applied"] == 1
    assert response["rescan"] == {"status": "error", "message": "codeql database creation failed"}


def test_the_reviewers_manifest_survives_the_rescan_for_metrics(monkeypatch):
    reviewed = OccurrenceManifest(
        occurrences=[CodeOccurrence(file_path="/repo/app.py", line_start=5, line_end=5, snippet="x",
                                    package_name="python", api_call="Callable",
                                    api_path="collections.Callable", api_status="removed")],
        search_summary="scan", empty=False,
    )
    board = Blackboard(spec=minimal_migration_spec(), manifest=reviewed)
    after = OccurrenceManifest(occurrences=[], search_summary="rescan", empty=True)

    def rescan(b):
        b.manifest = after
        return {"status": "ok", "remaining_removed": 0, "removed_members": []}

    _apply_and_test(board, rescan, monkeypatch)
    _apply_and_test(board, rescan, monkeypatch)  # a second wave must not overwrite the copy

    assert board.manifest is after and board.reviewed_manifest is reviewed
    assert board.remaining_removed == 0


def test_the_reviewers_manifest_is_frozen_at_the_first_apply_even_without_a_rescan(monkeypatch):
    reviewed = OccurrenceManifest(occurrences=[], search_summary="first scan", empty=True)
    board = Blackboard(spec=minimal_migration_spec(), manifest=reviewed)

    _apply_and_test(board, None, monkeypatch)
    # Any later manifest describes the patched tree, so metrics must keep this one.
    board.manifest = OccurrenceManifest(occurrences=[], search_summary="post-fix scan", empty=True)

    assert board.reviewed_manifest is reviewed


def test_an_approved_review_passes_the_contexts_rescan_into_validation(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec(), proposed=ProposedPatchBatch(
        patches=[ProposedPatch(file_path="app.py", unified_diff="d", occurrence_ids=[], rationale="r")],
        wave_id=1,
    ))
    seen = {}

    def fake_validation(b, rescan):
        seen["rescan"] = rescan
        return {"status": "ok", "tests_ran": True, "next_action": None, "passed": True}

    monkeypatch.setattr(ot, "invoke_patch_reviewer", lambda *a, **k: {"batch_decision": "approve"})
    monkeypatch.setattr(ot, "apply_approved_batch_and_run_tests", fake_validation)
    sentinel = lambda b: {"status": "ok", "remaining_removed": 0}

    ctx = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=sentinel)
    result = ctx.run_patch_reviewer()

    assert seen["rescan"] is sentinel
    assert result["validation"]["passed"] is True


def test_the_builder_wires_the_rescan(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    monkeypatch.setattr(ot, "rescan_after_apply", lambda b: {"status": "ok", "remaining_removed": 0})
    tools = ot.build_orchestrator_tools(board, BudgetTracker(board))

    assert {t.name for t in tools} == {
        "read_blackboard_status", "run_code_reviewer", "run_web_search",
        "run_fixer", "run_patch_reviewer",
    }


@pytest.mark.parametrize(
    "tool, delegate",
    [("run_fixer", "invoke_fixer"), ("run_web_search", "invoke_web_search"), ("run_patch_reviewer", "invoke_patch_reviewer")],
)
def test_a_budget_stop_inside_a_subagent_ends_the_run_instead_of_becoming_a_tool_error(monkeypatch, tool, delegate):
    board = Blackboard(spec=minimal_migration_spec())
    board.proposed = ProposedPatchBatch(
        wave_id=1,
        patches=[ProposedPatch(file_path="a.py", unified_diff="", occurrence_ids=[], rationale="")],
    )
    tracker = BudgetTracker(board)
    ctx = ot.OrchestratorToolContext(board=board, tracker=tracker)

    def over_budget(*_args, **_kwargs):
        raise BudgetExceeded("llm_calls", limits=tracker.limits, board=board)

    monkeypatch.setattr(ot, delegate, over_budget)
    with pytest.raises(BudgetExceeded):
        getattr(ctx, tool)()


def test_a_revise_review_lands_its_approved_files_and_reports_the_tests(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec(), proposed=ProposedPatchBatch(
        patches=[ProposedPatch(file_path="app.py", unified_diff="d", occurrence_ids=[], rationale="r")],
        wave_id=1,
    ))
    seen = {}

    def fake_partial(b, rescan):
        seen["rescan"] = rescan
        return {"status": "ok", "tests_ran": True, "next_action": "run_fixer", "passed": False,
                "failure_kind": "collection", "applied_files": ["app.py"], "sent_back_files": ["lib.py"]}

    monkeypatch.setattr(ot, "invoke_patch_reviewer", lambda *a, **k: {"batch_decision": "revise"})
    monkeypatch.setattr(ot, "apply_approved_part_and_run_tests", fake_partial)
    sentinel = lambda b: {"status": "ok", "remaining_removed": 3}

    result = ot.OrchestratorToolContext(board=board, tracker=BudgetTracker(board), rescan=sentinel).run_patch_reviewer()

    assert seen["rescan"] is sentinel
    assert result["validation"]["applied_files"] == ["app.py"]
    assert result["failure_kind"] == "collection" and result["next_action"] == "run_fixer"


def test_the_orchestrator_model_sees_only_the_run_tools(monkeypatch):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage, HumanMessage

    from graph import deep_orchestrator as do

    offered: list[set[str]] = []

    class Recorder(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            offered.append({getattr(t, "name", None) or t["function"]["name"] for t in tools})
            return self

    monkeypatch.setattr(do, "make_chat_model", lambda **_: Recorder(messages=iter([AIMessage(content="done")])))
    board = Blackboard(spec=minimal_migration_spec())
    do.build_orchestrator_agent(board, BudgetTracker(board)).invoke({"messages": [HumanMessage(content="go")]})

    assert offered == [{"read_blackboard_status", "run_code_reviewer", "run_web_search", "run_fixer", "run_patch_reviewer"}]
