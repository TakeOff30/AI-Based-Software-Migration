"""What the orchestrator and the reviewer learn between rounds, and the reviewer's rules for test files."""

import json

import pytest

from graph.orchestrator_tools import OrchestratorToolContext
from graph.subagents.patch_reviewer import build_patch_reviewer_task, build_trivial_patch_review
from models import Blackboard, CodeOccurrence, OccurrenceManifest, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from models.testing import OracleRun, TestEditRecord, TestFailure, TestRunSnapshot
from system_prompts import fixer_migrator_system_prompt, patch_reviewer_system_prompt
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetLimits, BudgetTracker


def _patch(path: str) -> ProposedPatch:
    return ProposedPatch(file_path=path, unified_diff="--- a\n+++ b\n@@\n-old\n+new\n", occurrence_ids=[], rationale="")


def _harness_board(tmp_path, *paths: str) -> Blackboard:
    rows = [CodeOccurrence(file_path=str(tmp_path / p), line_start=1, line_end=1, snippet="x", package_name="litellm",
                           api_call="completion") for p in paths]
    spec = minimal_migration_spec(target_repo_path=tmp_path).model_copy(
        update={"test_edit_policy": "harness_only", "protected_test_paths": ["tests/oracle"]}
    )
    return Blackboard(
        spec=spec,
        manifest=OccurrenceManifest(occurrences=[], test_occurrences=rows, search_summary="", empty=False),
        proposed=ProposedPatchBatch(wave_id=1, patches=[_patch(str(tmp_path / p)) for p in paths]),
    )


@pytest.mark.parametrize("path", ["tests/conftest.py", "tests/clients/conftest.py", "tests/oracle/test_http.py"])
def test_the_fast_path_never_approves_a_conftest_or_a_protected_file(tmp_path, path):
    assert build_trivial_patch_review(_harness_board(tmp_path, path)) is None


def test_the_fast_path_gives_a_rationale_for_a_test_file_it_approves(tmp_path):
    review = build_trivial_patch_review(_harness_board(tmp_path, "tests/clients/test_lm.py"))

    assert review is not None and review.items[0].rationale


def test_approving_a_test_file_needs_a_rationale():
    from graph.orchestrator_delegate import _answer_tool

    tool = _answer_tool(PatchReview, check=lambda review: review.unexplained_test_approvals(lambda p: "tests/" in p))
    item = {"decision": "approve", "scope_ok": True, "minimal_ok": True}
    answer = {"batch_decision": "approve", "reviewer_summary": "ok", "items": [
        {**item, "file_path": "tests/test_lm.py"}, {**item, "file_path": "dspy/clients/lm.py"}]}

    refused, artifact = tool.func(**answer)
    assert artifact is None and "tests/test_lm.py" in refused and "rationale" in refused

    answer["items"][0]["rationale"] = "moves the completion mock to any_llm.completion"
    _, artifact = tool.func(**answer)
    assert isinstance(artifact, PatchReview)


def test_the_reviewer_sees_the_last_rounds_failing_tests(tmp_path):
    board = _harness_board(tmp_path, "dspy/clients/lm.py")
    board.last_test = TestRunSnapshot(
        status="failure", passed=False,
        oracle=OracleRun(passed=19, failed=2, failing_ids=["test_http_oracle.py::test_retry"]),
        failures=[TestFailure(test_id="tests/clients/test_lm.py::test_x", error_type="E", error_message="m", traceback="")],
    )

    payload = json.loads(build_patch_reviewer_task(board).split("\nOccurrenceManifest")[0])

    assert payload["last_test"]["oracle_failing_ids"] == ["test_http_oracle.py::test_retry"]
    assert payload["last_test"]["failing_ids"] == ["tests/clients/test_lm.py::test_x"]


@pytest.mark.parametrize("prompt", [patch_reviewer_system_prompt, fixer_migrator_system_prompt])
def test_both_prompts_forbid_library_stand_ins_and_promise_no_safety_net(prompt):
    for rule in ("sys.modules", "fallback", "setattr", "try/except"):
        assert rule in prompt
    assert "reverts such edits" not in prompt


def _ctx(board: Blackboard) -> OrchestratorToolContext:
    return OrchestratorToolContext(board=board, tracker=BudgetTracker(board, BudgetLimits(llm_calls_limit=500)))


def test_run_fixer_returns_the_fixer_summary_and_api_mappings(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())

    def fixer(board, tracker, **kwargs):
        board.proposed = ProposedPatchBatch(wave_id=1, fixer_summary="lm.py now calls any_llm.completion",
                                            api_mappings={"litellm.completion": "any_llm.completion"},
                                            patches=[_patch("dspy/clients/lm.py")])
        return {"status": "ok", "patches": 1}

    monkeypatch.setattr("graph.orchestrator_tools.invoke_fixer", fixer)

    result = _ctx(board).run_fixer()

    assert result["fixer_summary"] == "lm.py now calls any_llm.completion"
    assert result["api_mappings"] == {"litellm.completion": "any_llm.completion"}
    assert result["patch_files"] == ["dspy/clients/lm.py"]


def test_run_patch_reviewer_returns_its_summary_reasons_and_accepted_test_edits(tmp_path, monkeypatch):
    board = _harness_board(tmp_path, "dspy/clients/lm.py", "tests/test_lm.py")
    review = PatchReview(
        batch_decision="revise", reviewer_summary="lm.py still imports litellm",
        items=[
            PatchReviewItem(file_path=str(tmp_path / "dspy/clients/lm.py"), decision="revise", scope_ok=True,
                            minimal_ok=True, revise_instructions="drop the litellm import"),
            PatchReviewItem(file_path=str(tmp_path / "tests/test_lm.py"), decision="approve", scope_ok=True,
                            minimal_ok=True, rationale="mock moved to any_llm"),
        ],
    )

    def reviewer(board, tracker, **kwargs):
        board.last_review = review
        return {"status": "ok", "batch_decision": "revise"}

    def partial(board, rescan=None):
        board.test_edit_log.append(TestEditRecord(wave=1, file_path=str(tmp_path / "tests/test_lm.py"), verdict="accepted"))
        return {"status": "ok", "tests_ran": True, "passed": False, "next_action": "run_fixer"}

    monkeypatch.setattr("graph.orchestrator_tools.invoke_patch_reviewer", reviewer)
    monkeypatch.setattr("graph.orchestrator_tools.apply_approved_part_and_run_tests", partial)

    result = _ctx(board).run_patch_reviewer()

    assert result["reviewer_summary"] == "lm.py still imports litellm"
    assert result["revise_reasons"] == {str(tmp_path / "dspy/clients/lm.py"): "drop the litellm import"}
    assert result["accepted_test_edits"] == [str(tmp_path / "tests/test_lm.py")]


def test_rescan_directives_are_kept_next_to_the_test_failures(tmp_path, monkeypatch):
    from graph import utils as graph_utils

    target = tmp_path / "t"
    target.mkdir()
    (target / "a.py").write_text("x = 1\n")
    board = Blackboard(
        spec=minimal_migration_spec(target_repo_path=target),
        proposed=ProposedPatchBatch(wave_id=1, patches=[ProposedPatch(
            file_path=str(target / "a.py"), unified_diff="--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
            occurrence_ids=[], rationale="")]),
        last_review=PatchReview(items=[], batch_decision="approve", reviewer_summary="ok"),
    )

    def failing(board):
        board.last_test = TestRunSnapshot(status="failure", passed=False, failed_tests=1, total_tests=1, failures=[
            TestFailure(test_id="t", error_type="TypeError", error_message="boom", traceback="")])
        return board.last_test

    monkeypatch.setattr(graph_utils, "run_migration_tests", failing)
    rescan = lambda board: {"remaining_removed": 1, "removed_members": ["litellm.completion  a.py:1"]}  # noqa: E731

    graph_utils.apply_approved_batch_and_run_tests(board, rescan)

    assert "litellm.completion  a.py:1" in board.fixer_directives
    assert "TypeError: boom" in board.fixer_directives
