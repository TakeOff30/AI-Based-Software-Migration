"""What the orchestrator and the reviewer learn between rounds, and the reviewer's rules for test files."""

import pytest

from graph.subagents.patch_reviewer import build_trivial_patch_review
from models import Blackboard, CodeOccurrence, OccurrenceManifest, PatchReview, ProposedPatch, ProposedPatchBatch
from models.testing import TestFailure, TestRunSnapshot
from tests.conftest import minimal_migration_spec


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
