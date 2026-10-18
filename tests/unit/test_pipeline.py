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

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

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



from graph.deep_orchestrator import (
    build_orchestrator_initial_message,
    derive_migration_outcome,
    run_deep_orchestrator_node,
)
from models import (
    Blackboard,
    PatchReview,
    ProposedPatchBatch,
)
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec


def test_build_orchestrator_initial_message_omits_full_task_examples():
    board = Blackboard(spec=minimal_migration_spec())
    message = build_orchestrator_initial_message(board)
    assert "task_examples" not in message
    assert "run_code_reviewer" in message
    assert "orchestrator_instructions" in message
    assert "fixer_task_example" not in message
    assert "apply_approved_patches" not in message
    assert "run_tests_after_apply" not in message
    assert "validation_guidance" in message


def test_substitution_tells_the_orchestrator_what_replaces_what():
    from models import SBOMDiff

    spec = minimal_migration_spec().model_copy(update={
        "migration_type": "substitution",
        "source_libraries": ["requests", "requests-oauthlib"],
        "target_libraries": ["httpx", "oauthlib"],
        "sbom_diff": SBOMDiff(added={"httpx": "0.28.1"}, removed={"requests": "2.34.2", "requests-oauthlib": "2.0.0"}),
    })
    message = build_orchestrator_initial_message(Blackboard(spec=spec))

    assert "Replace requests, requests-oauthlib with httpx, oauthlib." in message
    payload = json.loads(message[message.index("{"):])
    assert payload["migration_task"] == {
        "type": "substitution",
        "replace": ["requests", "requests-oauthlib"],
        "with": ["httpx", "oauthlib"],
        "target_versions": {"httpx": "0.28.1"},
        "now_direct": {},
    }
    assert "changed_packages" not in payload["migration_spec_summary"]


def test_a_version_upgrade_keeps_the_original_orchestrator_message():
    message = build_orchestrator_initial_message(Blackboard(spec=minimal_migration_spec()))
    assert "migration_task" not in message and "Replace " not in message


def test_run_deep_orchestrator_handles_graph_recursion_error(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    state = {"blackboard": board.model_dump(mode="json")}

    class _FakeAgent:
        def invoke(self, *_args, **_kwargs):
            from langgraph.errors import GraphRecursionError

            raise GraphRecursionError("Recursion limit of 64 reached")

    monkeypatch.setattr(
        "graph.deep_orchestrator.build_orchestrator_agent",
        lambda *_args, **_kwargs: _FakeAgent(),
    )
    monkeypatch.setattr("graph.deep_orchestrator.build_pipeline_callbacks", lambda **_kwargs: [])
    monkeypatch.setattr("graph.deep_orchestrator.run_budget_exhaustion_fallback", lambda *_args, **_kwargs: False)

    result = run_deep_orchestrator_node(state)
    outcome = result["outcome"]
    assert outcome["status"] == "abort"
    # The cause is kept: an evaluation must tell a recursion stop from the orchestrator giving up.
    assert outcome["abort_reason"].startswith("Orchestrator recursion limit reached")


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
        input_tokens=1200,
        output_tokens=300,
    )
    outcome = derive_migration_outcome(board)
    assert outcome.status == "success"
    assert outcome.tests_passed is True
    assert (outcome.input_tokens, outcome.output_tokens) == (1200, 300)


def test_derive_migration_outcome_abort_on_failed_tests():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_test=TestRunSnapshot(status="failure", passed=False, failed_tests=2),
        input_tokens=900,
        output_tokens=90,
    )
    outcome = derive_migration_outcome(board)
    assert outcome.status == "abort"
    assert outcome.tests_passed is False
    assert (outcome.input_tokens, outcome.output_tokens) == (900, 90)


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


def test_apply_approved_batch_and_run_tests_sets_fixer_directives_on_apply_failure(tmp_path):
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
    from graph.utils import apply_approved_batch_and_run_tests

    result = apply_approved_batch_and_run_tests(board)
    assert result["status"] == "ok"
    assert result["tests_ran"] is False
    assert result["next_action"] == "run_fixer"
    assert result["apply"]["failed"] == 1
    assert result["apply"]["applied"] == 0
    assert len(result["apply"]["errors"]) == 1
    assert board.fixer_directives
    assert "Patch apply failed" in board.fixer_directives



from graph.utils import (
    apply_approved_batch_and_run_tests,
    build_test_run_snapshot,
    build_test_run_summary,
    build_test_run_tool_response,
    format_test_failures_as_directives,
    parse_collection_failures_from_raw,
    parse_test_failures_from_raw,
    run_budget_exhaustion_fallback,
    summarize_test_snapshot,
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
    assert snap.failure_kind == "none"
    assert snap.total_tests == 3


PYTEST_COLLECTION_FAILURE_OUTPUT = """\
============================= test session starts ==============================
platform linux -- Python 3.12.11, pytest-8.4.1, pluggy-1.6.0
rootdir: /work
configfile: pytest.ini
collected 0 items / 3 errors

==================================== ERRORS ====================================
____________________ ERROR collecting tests/test_client.py _____________________
ImportError while importing test module '/work/tests/test_client.py'.
tests/test_common.py:4: in <module>
    from compas.robots import Configuration
E   ModuleNotFoundError: No module named 'compas.robots'
=========================== short test summary info ============================
ERROR tests/test_client.py
ERROR tests/test_common.py
ERROR tests/test_motion.py
!!!!!!!!!!!!!!!!!!! Interrupted: 3 errors during collection !!!!!!!!!!!!!!!!!!!!
============================== 3 errors in 0.84s ===============================
"""


def test_build_test_run_snapshot_pytest_collection_errors():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": PYTEST_COLLECTION_FAILURE_OUTPUT,
            "timed_out": False,
        }
    )
    assert snap.passed is False
    assert snap.total_tests == 0
    assert snap.failed_tests == 0
    assert snap.collection_errors == 3
    assert snap.failure_kind == "collection"


def test_build_test_run_tool_response_collection_failure():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": PYTEST_COLLECTION_FAILURE_OUTPUT,
            "timed_out": False,
        }
    )
    response = build_test_run_tool_response(snap)
    assert response["passed"] is False
    assert response["failure_kind"] == "collection"
    assert response["collection_errors"] == 3
    assert response["next_action"] == "run_fixer"
    assert "0 tests executed" in response["summary"]
    assert "ModuleNotFoundError" in response["top_failures"][0]
    assert "Interrupted: 3 errors during collection" in response["output_tail"]


def test_parse_collection_failures_from_raw_extracts_import_error():
    failures = parse_collection_failures_from_raw(PYTEST_COLLECTION_FAILURE_OUTPUT)
    assert len(failures) >= 1
    assert any("compas.robots" in failure.error_message for failure in failures)


PYTEST_TEST_FAILURE_OUTPUT = """\
============================= test session starts ==============================
collected 2 items

tests/test_a.py FF                                                       [100%]

=================================== FAILURES ===================================
__________________________________ test_load ___________________________________

    def test_load():
>       data = yaml.load(open("x.yml"))
E       TypeError: load() missing 1 required positional argument: 'Loader'

tests/test_a.py:5: TypeError
___________________________________ test_two ___________________________________

    def test_two():
>       assert f() == 2
E       assert 1 == 2

tests/test_a.py:9: AssertionError
=========================== short test summary info ============================
FAILED tests/test_a.py::test_load - TypeError: load() missing 1 required positional argument: 'Loader'
FAILED tests/test_a.py::test_two - assert 1 == 2
============================== 2 failed in 0.12s ===============================
"""


def _failed_run(raw_output: str) -> dict:
    return {"status": "success", "passed": False, "raw_output": raw_output, "timed_out": False}


def test_parse_test_failures_from_raw_splits_pytest_sections():
    failures = parse_test_failures_from_raw(PYTEST_TEST_FAILURE_OUTPUT)

    assert [f.test_id for f in failures] == ["test_load", "test_two"]
    assert failures[0].error_type == "TypeError"
    assert failures[0].error_message == "load() missing 1 required positional argument: 'Loader'"
    assert failures[1].error_type == "AssertionError"
    assert failures[1].error_message == "assert 1 == 2"


def test_build_test_run_snapshot_parses_test_failures():
    snap = build_test_run_snapshot(_failed_run(PYTEST_TEST_FAILURE_OUTPUT))

    assert [f.test_id for f in snap.failures] == ["test_load", "test_two"]


def test_build_test_run_snapshot_falls_back_to_collection_failures():
    snap = build_test_run_snapshot(_failed_run(PYTEST_COLLECTION_FAILURE_OUTPUT))

    assert snap.failures
    assert "compas.robots" in snap.failures[0].error_message


def test_summarize_test_snapshot_caps_failures_messages_and_tail():
    snap = build_test_run_snapshot(_failed_run(PYTEST_TEST_FAILURE_OUTPUT))

    summary = summarize_test_snapshot(snap, max_failures=1, message_chars=10, tail_chars=50)

    assert summary["passed"] is False
    assert summary["failure_kind"] == "test_failure"
    assert summary["summary"] == "2 of 2 test(s) failed."
    assert summary["failures"] == [
        {
            "test_id": "test_load",
            "error_type": "TypeError",
            "error_message": "load() mis",
            "file_path": "tests/test_a.py",
            "line_number": 5,
            "tests": 1,
            "traceback": "E       TypeError: load() missing 1 required positional argument: 'Loader'",
        }
    ]
    assert summary["output_tail"] == snap.feedback_tail[-50:]


def test_summarize_test_snapshot_of_a_passing_run_has_no_output():
    snap = build_test_run_snapshot(
        {"status": "success", "passed": True, "raw_output": "===== 3 passed in 1.2s =====", "timed_out": False}
    )

    assert summarize_test_snapshot(snap) == {"passed": True, "summary": "All 3 test(s) passed."}
    assert summarize_test_snapshot(None) is None


def _pyswarms_like_output(summary_lines: int = 200) -> str:
    """A failing run whose FAILURES section sits above more short-summary lines than the kept tail."""
    section = (
        "=================================== FAILURES ===================================\n"
        "_______________________ TestRandom.test_compute_gbest ________________________\n"
        "\n"
        "    def test_compute_gbest(self, swarm):\n"
        ">       best_pos, best_cost = topology.compute_gbest(swarm, k=2)\n"
        "\n"
        "tests/backend/topology/test_random.py:25: \n"
        "_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _\n"
        "\n"
        "    def compute_gbest(self, swarm, k):\n"
        ">       self.neighbor_idx = np.array(\n"
        "            [adj_matrix[i].nonzero()[0] for i in range(swarm.n_particles)]\n"
        "        )\n"
        "E       ValueError: setting an array element with a sequence. The requested array has an inhomogeneous shape after 1 dimensions.\n"
        "\n"
        "pyswarms/backend/topology/random.py:70: ValueError\n"
    )
    summary = "\n".join(
        f"ERROR tests/optimizers/test_general_optimizer.py::TestGeneralOptimizer::test_train_history[{i}]"
        for i in range(summary_lines)
    )
    return (
        section
        + "=========================== short test summary info ============================\n"
        + summary
        + "\n===== 30 failed, 414 passed, 12 skipped, 75 warnings, 12 errors in 23.74s ======\n"
    )


def test_test_counts_read_every_count_of_the_pytest_summary_line():
    snap = build_test_run_snapshot(_failed_run(_pyswarms_like_output()))

    assert (snap.total_tests, snap.passed_tests, snap.failed_tests) == (444, 414, 30)
    assert build_test_run_summary(snap) == "30 of 444 test(s) failed."


def test_failures_are_parsed_from_the_whole_output_not_only_the_kept_tail():
    snap = build_test_run_snapshot(_failed_run(_pyswarms_like_output()))

    [failure] = snap.failures
    assert failure.error_type == "ValueError"
    assert "inhomogeneous shape" in failure.error_message
    assert "FAILURES" not in snap.raw_output_tail


def test_a_failure_points_at_the_source_line_that_raised():
    [failure] = parse_test_failures_from_raw(_pyswarms_like_output())

    assert (failure.file_path, failure.line_number) == ("pyswarms/backend/topology/random.py", 70)


def test_a_failure_raised_in_the_test_itself_points_at_the_test():
    [failure] = parse_test_failures_from_raw(PYTEST_TEST_FAILURE_OUTPUT)[1:]

    assert (failure.file_path, failure.line_number) == ("tests/test_a.py", 9)


def test_failures_are_found_when_truncation_cut_off_the_failures_header():
    """run_tests keeps the last 2500 lines; pyswarms' 3596-line output lost its FAILURES header."""
    truncated = _pyswarms_like_output().split("\n", 1)[1]
    assert "= FAILURES =" not in truncated

    [failure] = parse_test_failures_from_raw(truncated)

    assert failure.error_type == "ValueError"
    assert failure.file_path == "pyswarms/backend/topology/random.py"


def test_the_summary_lists_each_distinct_failure_once_with_its_test_count():
    section = _pyswarms_like_output().split("=========================== short test summary info")[0]
    body = section.split("\n", 1)[1]
    repeated = "=================================== FAILURES ===================================\n" + "".join(
        body.replace("TestRandom.test_compute_gbest", f"TestRandom.test_{i}") for i in range(3)
    ) + PYTEST_TEST_FAILURE_OUTPUT.split("= FAILURES =")[1].split("\n", 1)[1]
    snap = build_test_run_snapshot(_failed_run(repeated))

    summary = summarize_test_snapshot(snap)

    assert [(f["test_id"], f["tests"]) for f in summary["failures"]] == [
        ("TestRandom.test_0", 3), ("test_load", 1), ("test_two", 1),
    ]


def test_format_test_failures_as_directives_includes_collection_summary():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": PYTEST_COLLECTION_FAILURE_OUTPUT,
            "timed_out": False,
        }
    )
    text = format_test_failures_as_directives(snap)
    assert "collection failed with 3 error(s)" in text
    assert "ModuleNotFoundError" in text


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


def test_apply_proposed_batch_applies_test_harness_edit_under_harness_only(tmp_path: Path) -> None:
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
    board.spec = board.spec.model_copy(update={"test_edit_policy": "harness_only"})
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


def test_build_proposed_patch_batch_diffs_staged_files_against_disk(tmp_path: Path):
    path = tmp_path / "validator.py"
    path.write_text("import pandas as pd\nx = pd.read_csv('f', on_bad_lines='ignore')\n", encoding="utf-8")
    staged = {str(path): "import pandas as pd\nx = pd.read_csv('f', on_bad_lines='skip')\n"}

    batch = build_proposed_patch_batch({"staged_files": staged}, wave_id=1)

    assert len(batch.patches) == 1
    assert "-x = pd.read_csv('f', on_bad_lines='ignore')" in batch.patches[0].unified_diff
    assert "+x = pd.read_csv('f', on_bad_lines='skip')" in batch.patches[0].unified_diff


def test_build_proposed_patch_batch_carries_forward_api_mappings():
    findings = _findings("app.py", "--- a/app.py\n+++ b/app.py\n-x\n+y\n")
    prior = {
        "patches": [],
        "wave_id": 1,
        "api_mappings": {"old.api": "new.api"},
    }
    batch = build_proposed_patch_batch(findings, wave_id=2, prior_proposed=prior)
    assert batch.api_mappings == {"old.api": "new.api"}


from graph.orchestrator_delegate import (
    _invoke_agent_with_structured_repair,
    _parse_structured_candidate,
    _structured_from_agent_result,
    invoke_fixer,
)
from graph.orchestrator_tools import OrchestratorToolContext
from graph.pipeline_errors import SubagentOutputError
from models.code_retriever import OccurrenceManifest
from utils.budget_tracker import BudgetLimits, BudgetTracker


def test_structured_from_agent_result_ignores_tool_messages():
    tool_payload = json.dumps({"status": "success", "content": "file body"})
    result = {
        "messages": [
            ToolMessage(content=tool_payload, name="read_file", tool_call_id="1"),
        ]
    }
    assert _structured_from_agent_result(result) is None


def test_structured_from_agent_result_prefers_structured_response():
    review = {"items": [], "batch_decision": "approve", "reviewer_summary": "ok"}
    result = {
        "structured_response": review,
        "messages": [
            ToolMessage(content='{"status":"success"}', name="read_file", tool_call_id="1"),
        ],
    }
    assert _structured_from_agent_result(result) == review


def test_structured_from_agent_result_accepts_ai_message():
    result = {
        "messages": [
            ToolMessage(content='{"status":"success"}', name="read_file", tool_call_id="1"),
            AIMessage(content='{"items":[],"batch_decision":"approve","reviewer_summary":"ok"}'),
        ]
    }
    structured = _structured_from_agent_result(result)
    assert isinstance(structured, str)
    assert "approve" in structured


def test_run_patch_reviewer_rejects_empty_proposed_batch():
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    result = ctx.run_patch_reviewer()
    assert result["status"] == "error"
    assert result["error_code"] == "precondition_failed"
    assert result["next_action"] == "run_fixer"


def test_run_patch_reviewer_blocks_repeat_failure_on_same_wave():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            wave_id=3,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix",
                )
            ],
        ),
    )
    tracker = BudgetTracker(board, BudgetLimits())
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    ctx._reviewer_failed_for_wave = 3
    result = ctx.run_patch_reviewer()
    assert result["status"] == "error"
    assert result["error_code"] == "subagent_failure"
    assert "already failed" in result["message"]


def _board_with_approved_patch(target, unified_diff: str) -> Blackboard:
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
            items=[],
            batch_decision="approve",
            reviewer_summary="ok",
        ),
    )


def test_run_patch_reviewer_on_approve_applies_and_runs_tests(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    diff_result = compute_diff(
        str(app_py),
        original_content="a = 1\n",
        modified_content="a = 2\n",
    )
    board = _board_with_approved_patch(target, diff_result["unified_diff"])

    monkeypatch.setattr(
        "graph.orchestrator_tools.invoke_patch_reviewer",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "subagent": "patch-reviewer-agent",
            "batch_decision": "approve",
        },
    )

    tracker = BudgetTracker(board, BudgetLimits())
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    def _passing_tests(board):
        snapshot = TestRunSnapshot(
            status="success", passed=True, total_tests=1, passed_tests=1
        )
        board.last_test = snapshot
        return snapshot

    monkeypatch.setattr("graph.utils.run_migration_tests", _passing_tests)

    result = ctx.run_patch_reviewer()
    assert result["batch_decision"] == "approve"
    assert result["passed"] is True
    assert result["next_action"] is None
    assert result["validation"]["tests_ran"] is True
    assert "a = 2" in app_py.read_text(encoding="utf-8")
    assert board.last_test is not None
    assert board.last_test.passed is True


def test_run_patch_reviewer_on_approve_sets_directives_when_tests_fail(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    diff_result = compute_diff(
        str(app_py),
        original_content="a = 1\n",
        modified_content="a = 2\n",
    )
    board = _board_with_approved_patch(target, diff_result["unified_diff"])
    failing_snapshot = TestRunSnapshot(
        status="failure",
        passed=False,
        failed_tests=1,
        total_tests=1,
        raw_output_tail="FAILED test_app.py::test_x - AssertionError",
    )

    monkeypatch.setattr(
        "graph.orchestrator_tools.invoke_patch_reviewer",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "subagent": "patch-reviewer-agent",
            "batch_decision": "approve",
        },
    )
    def _failing_tests(board):
        board.last_test = failing_snapshot
        return failing_snapshot

    monkeypatch.setattr("graph.utils.run_migration_tests", _failing_tests)

    tracker = BudgetTracker(board, BudgetLimits())
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    result = ctx.run_patch_reviewer()

    assert result["passed"] is False
    assert result["next_action"] == "run_fixer"
    assert board.last_test is failing_snapshot
    assert board.fixer_directives
    assert "FAILED" in board.fixer_directives or "failed" in board.fixer_directives.lower()


def test_run_patch_reviewer_on_revise_does_not_apply_or_test(monkeypatch):
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix",
                )
            ],
        ),
    )
    apply_called = {"count": 0}
    test_called = {"count": 0}

    monkeypatch.setattr(
        "graph.orchestrator_tools.invoke_patch_reviewer",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "subagent": "patch-reviewer-agent",
            "batch_decision": "revise",
        },
    )
    monkeypatch.setattr(
        "graph.orchestrator_tools.apply_approved_batch_and_run_tests",
        lambda *_args, **_kwargs: apply_called.__setitem__("count", apply_called["count"] + 1) or {},
    )
    monkeypatch.setattr(
        "graph.utils.run_migration_tests",
        lambda *_args, **_kwargs: test_called.__setitem__("count", test_called["count"] + 1),
    )

    tracker = BudgetTracker(board, BudgetLimits())
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    result = ctx.run_patch_reviewer()

    assert result["batch_decision"] == "revise"
    assert result["next_action"] == "run_fixer"
    assert apply_called["count"] == 0
    assert test_called["count"] == 0
    assert "validation" not in result


def test_apply_approved_batch_and_run_tests_success_after_apply(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    app_py = target / "app.py"
    app_py.write_text("a = 1\n", encoding="utf-8")
    diff_result = compute_diff(
        str(app_py),
        original_content="a = 1\n",
        modified_content="a = 2\n",
    )
    board = _board_with_approved_patch(target, diff_result["unified_diff"])
    def _passing_tests(board):
        snapshot = TestRunSnapshot(
            status="success", passed=True, total_tests=2, passed_tests=2
        )
        board.last_test = snapshot
        return snapshot

    monkeypatch.setattr("graph.utils.run_migration_tests", _passing_tests)

    result = apply_approved_batch_and_run_tests(board)
    assert result["tests_ran"] is True
    assert result["passed"] is True
    assert result["next_action"] is None
    assert board.last_test is not None
    assert board.last_test.passed is True


def test_run_fixer_allows_repeated_empty_waves(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())

    monkeypatch.setattr(
        "graph.orchestrator_tools.invoke_fixer",
        lambda *_args, **_kwargs: {"status": "ok", "subagent": "fixer-agent", "patches": 0, "wave_id": 1},
    )
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    assert ctx.run_fixer()["patches"] == 0
    assert ctx.run_fixer()["patches"] == 0


def test_run_code_reviewer_returns_error_without_blocking(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())
    calls = {"count": 0}

    def _fail(*_args, **_kwargs):
        calls["count"] += 1
        raise ValueError("reviewer failed")

    monkeypatch.setattr("graph.orchestrator_tools.invoke_codeql_code_reviewer", _fail)
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    assert ctx.run_code_reviewer()["status"] == "error"
    assert ctx.run_code_reviewer()["status"] == "error"
    assert calls["count"] == 2


def test_parse_structured_candidate_accepts_model_instance():
    manifest = OccurrenceManifest(occurrences=[], search_summary="ok", empty=True)
    parsed, error = _parse_structured_candidate(manifest, OccurrenceManifest)
    assert error is None
    assert parsed is manifest


def test_invoke_agent_with_structured_repair_reprompts_on_bad_json():
    manifest = OccurrenceManifest(
        occurrences=[],
        search_summary="searched",
        empty=True,
        coverage="complete",
    )
    calls = {"count": 0}

    class _FakeAgent:
        def stream(self, inputs, _config, *, stream_mode=None):
            calls["count"] += 1
            if calls["count"] == 1:
                yield {"messages": [AIMessage(content="not json at all")]}
                return
            calls["repair_prompt"] = inputs["messages"][-1].content
            yield {"structured_response": manifest}

    result = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=OccurrenceManifest,
        agent_name="web-search-agent",
    )
    assert calls["count"] == 2
    assert result.coverage == "complete"
    assert "could not be parsed as valid OccurrenceManifest" in calls["repair_prompt"]


def test_invoke_agent_with_structured_repair_raises_after_failed_repair():
    class _FakeAgent:
        def stream(self, _inputs, _config, *, stream_mode=None):
            yield {"messages": [AIMessage(content="still not json")]}

    with pytest.raises(SubagentOutputError, match="after repair"):
        _invoke_agent_with_structured_repair(
            _FakeAgent(),
            initial_messages=[HumanMessage(content="task")],
            config={},
            schema=OccurrenceManifest,
            agent_name="web-search-agent",
        )


def test_invoke_fixer_merges_empty_batch(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())

    class _FakeGraph:
        def invoke(self, *_args, **_kwargs):
            return {
                "structured_response": ProposedPatchBatch(patches=[], wave_id=1),
                "migrator_findings": {
                    "essential_tool_outputs": [],
                    "compute_diff_tool_count": 0,
                    "inline_edits_recovered": 0,
                },
            }

    monkeypatch.setattr(
        "graph.orchestrator_delegate.compile_fixer_graph",
        lambda *_args, **_kwargs: _FakeGraph(),
    )
    result = invoke_fixer(board, tracker)
    assert result["patches"] == 0
    assert result["status"] == "ok"
    assert result["reason"] == "no_edits_proposed"
    assert "next_action" not in result
    assert board.proposed is not None


def test_invoke_fixer_tells_the_orchestrator_that_the_round_hit_its_call_cap(monkeypatch):
    # dolphinscheduler pilot 3: four rounds ended at the cap mid-edits and the orchestrator read only "Migrated 7 file(s)".
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())
    patch = ProposedPatch(file_path="app/a.py", unified_diff="@@ -1 +1 @@\n-a\n+b\n", occurrence_ids=[], rationale="r")

    class _FakeGraph:
        def __init__(self, capped):
            self.capped = capped

        def invoke(self, *_args, **_kwargs):
            board.llm_calls += 54  # 6 of the 60 are held back for a repair turn that did not run
            batch = ProposedPatchBatch(patches=[patch], wave_id=1, fixer_summary="Migrated 1 file(s)")
            return {"structured_response": batch, "round_cap_hit": self.capped}

    monkeypatch.setattr("graph.orchestrator_delegate.compile_fixer_graph", lambda *_a, **_k: _FakeGraph(True))
    capped = invoke_fixer(board, tracker, round_call_cap=60)
    assert capped["round_capped"] is True
    assert "used 54 of its 60 model calls" in capped["round_cap_note"]
    assert "run_fixer" in capped["round_cap_note"]

    monkeypatch.setattr("graph.orchestrator_delegate.compile_fixer_graph", lambda *_a, **_k: _FakeGraph(False))
    assert invoke_fixer(board, tracker, round_call_cap=54)["round_capped"] is False


def test_invoke_fixer_empty_batch_after_compact_prior_does_not_crash(monkeypatch):
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(patches=[], wave_id=1, fixer_summary="prior empty"),
    )
    tracker = BudgetTracker(board, BudgetLimits())

    class _FakeGraph:
        def invoke(self, *_args, **_kwargs):
            return {
                "structured_response": ProposedPatchBatch(patches=[], wave_id=1),
                "migrator_findings": {
                    "essential_tool_outputs": [],
                    "compute_diff_tool_count": 0,
                    "inline_edits_recovered": 0,
                },
            }

    monkeypatch.setattr(
        "graph.orchestrator_delegate.compile_fixer_graph",
        lambda *_args, **_kwargs: _FakeGraph(),
    )
    result = invoke_fixer(board, tracker)
    assert result["status"] == "ok"
    assert result["patches"] == 0


def test_run_fixer_passes_orchestrator_instructions(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())
    captured: dict[str, str | None] = {}

    def _invoke(*_args, **kwargs):
        captured["instructions"] = kwargs.get("orchestrator_instructions")
        return {"status": "ok", "subagent": "fixer-agent", "patches": 1, "wave_id": 1}

    monkeypatch.setattr("graph.orchestrator_tools.invoke_fixer", _invoke)
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    ctx.run_fixer(orchestrator_instructions="Focus on test files")
    assert captured["instructions"] == "Focus on test files"


def test_invoke_fixer_raises_subagent_output_error_when_no_batch(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())

    class _FakeGraph:
        def invoke(self, *_args, **_kwargs):
            return {"structured_response": None}

    monkeypatch.setattr(
        "graph.orchestrator_delegate.compile_fixer_graph",
        lambda *_args, **_kwargs: _FakeGraph(),
    )
    with pytest.raises(SubagentOutputError, match="structured_response"):
        invoke_fixer(board, tracker, orchestrator_instructions="fix imports")



def _resume_fixture(monkeypatch, script):
    """A fake orchestrator agent driven by `script`: one callable per invoke, given the
    board and the incoming messages; returns the AI messages to append."""
    from langchain_core.messages import AIMessage

    board = Blackboard(spec=minimal_migration_spec())
    calls: list[list] = []
    captured: dict = {}

    class _FakeAgent:
        def invoke(self, payload, *_args, **_kwargs):
            incoming = list(payload["messages"])
            calls.append(incoming)
            step = script[len(calls) - 1]
            step(captured["board"])
            return {"messages": incoming + [AIMessage(content="")]}

    def fake_build(board_arg, *_args, **_kwargs):
        captured["board"] = board_arg
        return _FakeAgent()

    monkeypatch.setattr("graph.deep_orchestrator.build_orchestrator_agent", fake_build)
    monkeypatch.setattr("graph.deep_orchestrator.build_pipeline_callbacks", lambda **_kwargs: [])
    monkeypatch.setattr("graph.deep_orchestrator.run_budget_exhaustion_fallback", lambda *_a, **_k: False)
    monkeypatch.setattr("graph.deep_orchestrator.sync_blackboard_from_messages", lambda *_a, **_k: None)
    return board, calls


def _leave_patch_unreviewed(board):
    board.proposed = ProposedPatchBatch(patches=[ProposedPatch(file_path="a.py", unified_diff="x",
                                                                occurrence_ids=[], rationale="r")], wave_id=1)


def _finish_successfully(board):
    board.last_review = PatchReview(items=[], batch_decision="approve", reviewer_summary="ok")
    board.last_test = TestRunSnapshot(status="success", passed=True)


def test_orchestrator_is_resumed_when_it_stops_with_unfinished_work(monkeypatch):
    # The free endpoint sometimes answers with an empty message; the agent loop reads
    # that as "done" while a proposed batch still waits for review.
    board, calls = _resume_fixture(monkeypatch, [_leave_patch_unreviewed, _finish_successfully])

    result = run_deep_orchestrator_node({"blackboard": board.model_dump(mode="json")})

    assert result["outcome"]["status"] == "success"
    assert len(calls) == 2
    nudge = calls[1][-1]
    assert nudge.type == "human" and "not finished" in nudge.content
    assert "run_patch_reviewer" in nudge.content


def test_resumes_are_capped_and_an_aborting_review_is_respected(monkeypatch):
    monkeypatch.setenv("ORCHESTRATOR_MAX_RESUMES", "2")
    board, calls = _resume_fixture(monkeypatch, [_leave_patch_unreviewed] * 3)
    result = run_deep_orchestrator_node({"blackboard": board.model_dump(mode="json")})
    assert result["outcome"]["status"] == "abort" and len(calls) == 3

    def reviewer_aborted(b):
        _leave_patch_unreviewed(b)
        b.last_review = PatchReview(items=[], batch_decision="abort", reviewer_summary="cannot migrate")

    board, calls = _resume_fixture(monkeypatch, [reviewer_aborted])
    result = run_deep_orchestrator_node({"blackboard": board.model_dump(mode="json")})
    assert result["outcome"]["status"] == "abort" and len(calls) == 1


def test_retry_rounds_run_the_round_test_command_when_one_is_set(tmp_path, monkeypatch):
    from graph import utils as graph_utils

    commands: list[str] = []

    def fake_run_tests(command, cwd, **_):
        commands.append(command)
        return {"status": "passed", "passed": True, "output": "1 passed"}

    monkeypatch.setattr(graph_utils.execution, "run_tests", fake_run_tests)
    spec = minimal_migration_spec(source_repo_path=tmp_path, target_repo_path=tmp_path)
    graph_utils.run_migration_tests(Blackboard(spec=spec))
    graph_utils.run_migration_tests(
        Blackboard(spec=spec.model_copy(update={"round_test_command": "pytest --maxfail=25"}))
    )

    assert commands == [spec.test_command, "pytest --maxfail=25"]


def test_study_callbacks_from_the_graph_config_reach_every_orchestrator_agent(monkeypatch):
    from langchain_core.callbacks import BaseCallbackHandler

    board = Blackboard(spec=minimal_migration_spec())
    seen: dict = {}

    class _DoneAgent:
        def invoke(self, payload, *_args, **_kwargs):
            return {"messages": list(payload["messages"])}

    def fake_build(_board, _tracker, callbacks=None):
        seen["callbacks"] = callbacks
        return _DoneAgent()

    monkeypatch.setattr("graph.deep_orchestrator.build_orchestrator_agent", fake_build)
    monkeypatch.setattr("graph.deep_orchestrator.sync_blackboard_from_messages", lambda *_a, **_k: None)
    monkeypatch.setattr("graph.deep_orchestrator.run_budget_exhaustion_fallback", lambda *_a, **_k: False)
    handler = BaseCallbackHandler()

    run_deep_orchestrator_node(
        {"blackboard": board.model_dump(mode="json")},
        {"configurable": {"study_callbacks": [handler]}},
    )

    assert handler in seen["callbacks"]


def test_study_callbacks_reach_the_orchestrator_through_the_compiled_graph(monkeypatch):
    # Calling the node directly skips LangGraph, which only hands a node its config
    # when it recognises the parameter's annotation; this goes through the real graph.
    import graph.orchestrator_graph as orchestrator_graph
    from langchain_core.callbacks import BaseCallbackHandler

    seen: dict = {}

    class _DoneAgent:
        def invoke(self, payload, *_args, **_kwargs):
            return {"messages": list(payload["messages"])}

    def fake_build(_board, _tracker, callbacks=None):
        seen["callbacks"] = callbacks
        return _DoneAgent()

    monkeypatch.setattr(orchestrator_graph, "baseline_blackboard_node", lambda state: {})
    monkeypatch.setattr("graph.deep_orchestrator.build_orchestrator_agent", fake_build)
    monkeypatch.setattr("graph.deep_orchestrator.sync_blackboard_from_messages", lambda *_a, **_k: None)
    monkeypatch.setattr("graph.deep_orchestrator.run_budget_exhaustion_fallback", lambda *_a, **_k: False)
    workflow = orchestrator_graph.build_orchestrator_pipeline().compile()
    handler = BaseCallbackHandler()
    board = Blackboard(spec=minimal_migration_spec())

    list(workflow.stream(
        {"blackboard": board.model_dump(mode="json")},
        stream_mode="updates",
        config={"configurable": {"study_callbacks": [handler]}},
    ))

    assert handler in seen["callbacks"]


def test_pending_work_names_test_edits_reverted_by_the_gate():
    from graph.deep_orchestrator import pending_work
    from models import ExecutionReport, PatchResult

    board = Blackboard(
        spec=minimal_migration_spec(),
        last_review=PatchReview(items=[], batch_decision="approve", reviewer_summary="ok"),
        reviewer_rounds=1,
        last_apply=ExecutionReport(
            results=[PatchResult(file_path="tests/test_a.py", status="rejected", error="Test-edit gate refused")],
            iteration=1,
        ),
        last_test=TestRunSnapshot(status="failure", passed=False),
    )

    assert "test-edit gate" in pending_work(board)


def test_derive_migration_outcome_keeps_the_failing_output_tail():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_test=TestRunSnapshot(status="failure", passed=False, raw_output_tail="x" * 9000),
    )
    assert len(derive_migration_outcome(board).test_summary) == 8000


_DIGEST = {"summary": "searched numpy 2.0 notes", "notes": []}


def _dangling_search_turn() -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "web_search", "args": {"query": "numpy NaN"}, "id": "call-9"}],
    )


def test_structured_repair_recovers_a_partial_result_after_the_recursion_limit():
    from langgraph.errors import GraphRecursionError

    from models import ResearchDigest

    seen = []

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            seen.append((inputs, config))
            if len(seen) == 1:
                yield {"messages": [HumanMessage(content="task"), _dangling_search_turn()]}
                raise GraphRecursionError("limit")
            yield {"structured_response": ResearchDigest.model_validate(_DIGEST)}

    config = {"recursion_limit": 16, "configurable": {"budget_tracker": "t"}}
    digest = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config=config,
        schema=ResearchDigest,
        agent_name="web-search-agent",
        partial_hint="An empty notes list is acceptable.",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    repair_inputs, repair_config = seen[1]
    assert repair_config["recursion_limit"] == 6
    assert repair_config["configurable"] == {"budget_tracker": "t"}
    *_, closed, prompt = repair_inputs["messages"]
    assert isinstance(closed, ToolMessage) and closed.tool_call_id == "call-9"
    assert "ResearchDigest" in prompt.content and "An empty notes list is acceptable." in prompt.content


def test_structured_repair_keeps_an_answer_given_before_the_recursion_limit():
    from langgraph.errors import GraphRecursionError

    from models import ResearchDigest

    calls = []

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            calls.append(inputs)
            yield {"structured_response": ResearchDigest.model_validate(_DIGEST), "messages": []}
            raise GraphRecursionError("limit")

    digest = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    assert len(calls) == 1


def test_structured_repair_fails_when_the_repair_turn_hits_the_limit_too():
    from langgraph.errors import GraphRecursionError

    from models import ResearchDigest

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            yield {"messages": [HumanMessage(content="task"), _dangling_search_turn()]}
            raise GraphRecursionError("limit")

    with pytest.raises(SubagentOutputError):
        _invoke_agent_with_structured_repair(
            _FakeAgent(),
            initial_messages=[HumanMessage(content="task")],
            config={},
            schema=ResearchDigest,
            agent_name="web-search-agent",
        )


def test_structured_repair_reprompts_after_a_native_structured_output_parse_error():
    """With provider-native structured output (ChatOllama) a bad reply raises inside the run;
    gpt-oss's web-search handoff was lost after 10 searches instead of getting the repair turn."""
    from langchain.agents.structured_output import StructuredOutputValidationError

    from models import ResearchDigest

    seen = []
    research = [HumanMessage(content="task"), AIMessage(content="", tool_calls=[
        {"name": "web_search", "args": {"query": "numpy NaN"}, "id": "call-1"}]),
        ToolMessage(content="{}", tool_call_id="call-1")]
    bad_reply = AIMessage(content='{"notes": [{"api": "np.NaN"}]}')

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            seen.append(inputs)
            if len(seen) == 1:
                yield {"messages": research}
                raise StructuredOutputValidationError(
                    "ResearchDigest", ValueError("notes.0.package_name Field required"), bad_reply)
            yield {"structured_response": ResearchDigest.model_validate(_DIGEST)}

    digest = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    *kept, failed, prompt = seen[1]["messages"]
    assert kept == research and failed is bad_reply
    assert "could not be parsed as valid ResearchDigest" in prompt.content
    assert "package_name Field required" in prompt.content


def test_budget_spent_message_does_not_name_an_output_tool():
    """Under provider-native structured output there is no schema-named tool to call;
    gpt-oss called a non-existent `ResearchDigest` tool when told to."""
    from graph.orchestrator_delegate import _budget_spent_message
    from models import ResearchDigest

    text = _budget_spent_message(ResearchDigest, None).content

    assert "output tool" not in text and "ResearchDigest" in text


def test_run_web_search_refuses_an_identical_repeat_within_a_wave(monkeypatch):
    """Local gpt-oss re-asked for the same APIs four times after successful digests,
    spending most of a task's hour on research it already had."""
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())
    handoffs = []

    def _search(_board, _tracker, **kwargs):
        handoffs.append(kwargs)
        return {"status": "ok", "subagent": "web-search-agent", "notes": 2}

    monkeypatch.setattr("graph.orchestrator_tools.invoke_web_search", _search)
    ctx = OrchestratorToolContext(board=board, tracker=tracker)

    assert ctx.run_web_search(focus_apis="compas.robots")["notes"] == 2
    repeat = ctx.run_web_search(focus_apis=" Compas.Robots ", orchestrator_instructions="full JSON please")
    assert repeat["status"] == "error" and repeat["error_code"] == "duplicate_research"
    assert repeat["next_action"] == "run_fixer"
    assert ctx.run_web_search(focus_apis="compas.geometry")["status"] == "ok"
    board.wave = 1
    assert ctx.run_web_search(focus_apis="compas.robots")["status"] == "ok"
    assert len(handoffs) == 3


def test_run_web_search_allows_a_retry_after_a_failed_handoff(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())
    results = iter([ValueError("unparseable digest"), {"status": "ok", "subagent": "web-search-agent", "notes": 1}])

    def _search(*_args, **_kwargs):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("graph.orchestrator_tools.invoke_web_search", _search)
    ctx = OrchestratorToolContext(board=board, tracker=tracker)

    assert ctx.run_web_search(focus_apis="compas.robots")["status"] == "error"
    assert ctx.run_web_search(focus_apis="compas.robots")["status"] == "ok"


def test_structured_repair_keeps_the_research_when_the_provider_cannot_parse_a_tool_call():
    """Ollama answered gpt-oss's digest-as-tool-call with `error parsing tool call` (HTTP 500);
    the web-search handoff failed and its searches were lost."""
    from models import ResearchDigest

    seen = []
    research = [HumanMessage(content="task"), AIMessage(content="", tool_calls=[
        {"name": "web_search", "args": {"query": "pyspellchecker 0.8"}, "id": "call-1"}]),
        ToolMessage(content="{}", tool_call_id="call-1")]

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            seen.append(inputs)
            if len(seen) == 1:
                yield {"messages": research}
                raise RuntimeError("error parsing tool call: raw='{\"notes\": [ {\"api\": ' (status code: 500)")
            yield {"structured_response": ResearchDigest.model_validate(_DIGEST)}

    digest = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    *kept, prompt = seen[1]["messages"]
    assert kept == research
    assert "error parsing tool call" in prompt.content


def test_structured_repair_does_not_swallow_other_provider_errors():
    from models import ResearchDigest

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            yield {"messages": [HumanMessage(content="task")]}
            raise RuntimeError("401 invalid api key")

    with pytest.raises(RuntimeError, match="invalid api key"):
        _invoke_agent_with_structured_repair(
            _FakeAgent(),
            initial_messages=[HumanMessage(content="task")],
            config={},
            schema=ResearchDigest,
            agent_name="web-search-agent",
        )


def test_structured_repair_reads_json_wrapped_in_prose_from_a_native_reply():
    """gpt-oss's digest came back inside prose or a fence; LangChain's strict parse rejected it at
    char 0 and the handoff failed although the answer was there."""
    from langchain.agents.structured_output import StructuredOutputValidationError

    from models import ResearchDigest

    calls = []
    wrapped = AIMessage(content="Here is the digest:\n```json\n" + json.dumps(_DIGEST) + "\n```")

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            calls.append(inputs)
            yield {"messages": [HumanMessage(content="task")]}
            raise StructuredOutputValidationError("ResearchDigest", ValueError("Expecting value: line 1 column 1 (char 0)"), wrapped)

    digest = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    assert len(calls) == 1


def test_structured_repair_reads_json_wrapped_in_prose_from_the_repair_reply():
    from langchain.agents.structured_output import StructuredOutputValidationError
    from langgraph.errors import GraphRecursionError

    from models import ResearchDigest

    calls = []
    wrapped = AIMessage(content="Final answer:\n" + json.dumps(_DIGEST))

    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            calls.append(inputs)
            yield {"messages": [HumanMessage(content="task"), _dangling_search_turn()]}
            if len(calls) == 1:
                raise GraphRecursionError("limit")
            raise StructuredOutputValidationError("ResearchDigest", ValueError("char 0"), wrapped)

    digest = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    assert len(calls) == 2


class _AgentBuilt(Exception):
    pass


def _capture_agent_kwargs(monkeypatch) -> dict:
    captured = {}

    def _create_agent(**kwargs):
        captured.update(kwargs)
        raise _AgentBuilt

    monkeypatch.setattr("graph.orchestrator_delegate.create_agent", _create_agent)
    monkeypatch.setattr("graph.orchestrator_delegate.make_chat_model", lambda **_kwargs: object())
    return captured


def test_web_search_agent_finishes_by_calling_an_unforced_answer_tool(monkeypatch):
    """Provider-native output came back as Markdown, and a forced output tool (tool_choice="any")
    was answered with an empty error by gpt-oss's OpenRouter providers; an ordinary tool is not."""
    from graph.orchestrator_delegate import invoke_web_search

    captured = _capture_agent_kwargs(monkeypatch)
    board = Blackboard(spec=minimal_migration_spec())
    with pytest.raises(_AgentBuilt):
        invoke_web_search(board, BudgetTracker(board, BudgetLimits()))

    assert captured.get("response_format") is None
    assert any(t.name == "ResearchDigest" for t in captured["tools"])


def test_patch_reviewer_agent_finishes_by_calling_an_unforced_answer_tool(monkeypatch):
    from graph.orchestrator_delegate import invoke_patch_reviewer

    captured = _capture_agent_kwargs(monkeypatch)
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(wave_id=1, patches=[ProposedPatch(
            file_path="app/x.py", unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
            occurrence_ids=["app/x.py:1"], rationale="fix")]),
    )
    with pytest.raises(_AgentBuilt):
        invoke_patch_reviewer(board, BudgetTracker(board, BudgetLimits()))

    assert captured.get("response_format") is None
    assert any(t.name == "PatchReview" for t in captured["tools"])


def test_an_answer_tool_call_is_the_run_s_answer_despite_a_closing_remark():
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    from graph.orchestrator_delegate import _answer_tool
    from models import ResearchDigest

    class _Model(GenericFakeChatModel):
        def bind_tools(self, *_args, **_kwargs):
            return self

    replies = iter([AIMessage(content="", tool_calls=[
        {"name": "ResearchDigest", "args": _DIGEST, "id": "call-1"}]), AIMessage(content="done")])
    agent = create_agent(model=_Model(messages=replies), tools=[_answer_tool(ResearchDigest)])

    digest = _invoke_agent_with_structured_repair(
        agent,
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"


def test_an_invalid_answer_goes_back_to_the_model_and_its_corrected_answer_is_kept():
    """gpt-oss gave `new_api` as a list; with the run ending on any answer-tool call the error
    never reached the model and the handoff was lost."""
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    from graph.orchestrator_delegate import _answer_tool
    from models import ResearchDigest

    calls = []

    class _Model(GenericFakeChatModel):
        def bind_tools(self, *_args, **_kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            calls.append(messages)
            return super()._generate(messages, *args, **kwargs)

    invalid = {"notes": [{"package_name": "numpy", "old_api": "numpy.float", "new_api": ["float", "numpy.float64"],
                          "breaking_change": "removed", "source": "release notes", "confidence": "high"}],
               "summary": "numpy.float removed"}
    replies = iter([
        AIMessage(content="", tool_calls=[{"name": "ResearchDigest", "args": invalid, "id": "call-1"}]),
        AIMessage(content="", tool_calls=[{"name": "ResearchDigest", "args": _DIGEST, "id": "call-2"}]),
        AIMessage(content="done"),
    ])
    agent = create_agent(model=_Model(messages=replies), tools=[_answer_tool(ResearchDigest)])

    digest = _invoke_agent_with_structured_repair(
        agent,
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=ResearchDigest,
        agent_name="web-search-agent",
    )

    assert digest.summary == "searched numpy 2.0 notes"
    error_reply = calls[1][-1]
    assert isinstance(error_reply, ToolMessage) and error_reply.status == "error"
