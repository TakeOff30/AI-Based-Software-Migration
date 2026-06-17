"""Blackboard, orchestrator, patch apply, and migrator batch assembly."""



import pytest
from pydantic import ValidationError

from graph.blackboard_utils import merge_manifest, merge_patch_review, normalize_occurrence_ids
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


def test_merge_patch_review_sets_fixer_directives_only_when_tests_fail():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_test=TestRunSnapshot(status="failure", passed=False),
    )
    merge_patch_review(
        board,
        PatchReview(
            items=[],
            batch_decision="revise",
            reviewer_summary="fix imports",
        ),
    )
    assert board.fixer_directives == "fix imports"


def test_merge_patch_review_skips_fixer_directives_when_tests_pass():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_test=TestRunSnapshot(status="success", passed=True),
        fixer_directives="prior",
    )
    merge_patch_review(
        board,
        PatchReview(
            items=[],
            batch_decision="revise",
            reviewer_summary="tighten scope",
        ),
    )
    assert board.fixer_directives == "prior"
    assert board.last_review is not None
    assert board.last_review.reviewer_summary == "tighten scope"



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
    _register_migration_harness,
    build_orchestrator_initial_message,
    derive_migration_outcome,
    run_deep_orchestrator_node,
    run_deterministic_finish_hook,
)
from graph.utils import patches_already_applied_for_wave
from models import (
    Blackboard,
    PatchReview,
    ProposedPatch,
    ProposedPatchBatch,
)
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetTracker


def test_build_orchestrator_initial_message_omits_full_task_examples():
    board = Blackboard(spec=minimal_migration_spec())
    message = build_orchestrator_initial_message(board)
    assert "task_examples" not in message
    assert "run_code_reviewer" in message
    assert "orchestrator_instructions" in message
    assert "fixer_task_example" not in message
    assert "completion_gate" in message
    assert "run_fixer" in message
    assert "apply_approved_patches" not in message


def test_build_orchestrator_initial_message_includes_baseline_summary():
    board = Blackboard(
        spec=minimal_migration_spec(),
        baseline=TestRunSnapshot(
            status="timeout",
            passed=False,
            raw_output_tail="Test run timed out after 120s",
        ),
    )
    message = build_orchestrator_initial_message(board)
    assert "baseline_summary" in message
    assert "timed out" in message


def test_build_orchestrator_initial_message_includes_task_prompt():
    spec = minimal_migration_spec()
    spec = spec.model_copy(update={"task_prompt": "Custom FreshBrew task brief."})
    board = Blackboard(spec=spec)
    message = build_orchestrator_initial_message(board)
    assert message.startswith("Custom FreshBrew task brief.")
    assert "Run the migration orchestration workflow" in message


def test_register_migration_harness_includes_openai_keys(monkeypatch):
    import graph.deep_orchestrator as deep_orchestrator_module
    from deepagents.profiles.harness.harness_profiles import _get_harness_profile

    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("MODEL", "gpt-oss-120b")
    deep_orchestrator_module._HARNESS_REGISTERED = False
    _register_migration_harness()
    assert _get_harness_profile("openai") is not None
    assert _get_harness_profile("openrouter") is not None
    assert _get_harness_profile("openai:gpt-oss-120b") is not None


def test_run_deterministic_finish_hook_applies_and_tests(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    patch_file = target / "app.py"
    patch_file.write_text("a = 1\n", encoding="utf-8")
    board = Blackboard(
        spec=minimal_migration_spec(
            source_repo_path=tmp_path / "source",
            target_repo_path=target,
            test_command="echo ok",
        ),
        proposed=ProposedPatchBatch(
            patches=[
                ProposedPatch(
                    file_path=str(patch_file),
                    unified_diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n",
                    occurrence_ids=["app.py:1"],
                    rationale="test",
                )
            ],
            wave_id=1,
        ),
        last_test=TestRunSnapshot(status="failure", passed=False),
    )
    tracker = BudgetTracker(board)
    calls: list[str] = []

    def _chain(board_arg):
        calls.append("chain")
        board_arg.last_test = TestRunSnapshot(status="success", passed=True)
        return {"applied": 1, "failed": 0, "tests_passed": True, "tests": {"passed": True}}

    monkeypatch.setattr("graph.deep_orchestrator.apply_and_test_proposed_batch", _chain)

    assert run_deterministic_finish_hook(board, tracker) is True
    assert calls == ["chain"]


def test_run_deterministic_finish_hook_skips_when_tests_green(tmp_path):
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            patches=[
                ProposedPatch(
                    file_path="app.py",
                    unified_diff="--- a\n+++ b\n",
                    occurrence_ids=["app.py:1"],
                    rationale="test",
                )
            ],
            wave_id=1,
        ),
        last_test=TestRunSnapshot(status="success", passed=True),
    )
    tracker = BudgetTracker(board)
    assert run_deterministic_finish_hook(board, tracker) is False


def test_patches_already_applied_for_wave():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(patches=[], wave_id=3),
    )
    from models.migration_executor import ExecutionReport, PatchResult

    board.last_apply = ExecutionReport(
        results=[PatchResult(file_path="a.py", status="applied")],
        iteration=3,
    )
    assert patches_already_applied_for_wave(board) is True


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

    result = run_deep_orchestrator_node(state)
    outcome = result["outcome"]
    assert outcome["status"] == "abort"
    assert outcome["abort_reason"] == "Tests still failing after apply."


def test_derive_migration_outcome_success():
    board = Blackboard(
        spec=minimal_migration_spec(),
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


def test_derive_migration_outcome_success_with_revise_review_and_passing_tests():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_review=PatchReview(
            items=[],
            batch_decision="revise",
            reviewer_summary="could tighten",
        ),
        last_test=TestRunSnapshot(status="success", passed=True),
    )
    outcome = derive_migration_outcome(board)
    assert outcome.status == "success"
    assert outcome.tests_passed is True




from graph.orchestrator_tools import OrchestratorToolContext
from models import Blackboard, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetTracker


def test_apply_and_test_proposed_batch_sets_fixer_directives_on_apply_failure(tmp_path):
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
    )
    result = apply_and_test_proposed_batch(board)
    assert result["failed"] == 1
    assert result["applied"] == 0
    assert board.fixer_directives



from graph.utils import (
    apply_and_test_proposed_batch,
    build_test_run_snapshot,
    build_test_run_tool_response,
    format_test_failures_as_directives,
    parse_collection_failures_from_raw,
)
from models import Blackboard, PatchReview, ProposedPatch, ProposedPatchBatch
from models.patching import PatchReviewItem
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec
from tools.diff_tools import compute_diff
from utils.budget_tracker import BudgetLimits, BudgetTracker


def test_build_test_run_snapshot_maven_surefire_errors():
    raw = (
        "[INFO] --- maven-surefire-plugin:2.12.4:test (default-test) @ demo ---\n"
        "Tests run: 42, Failures: 0, Errors: 11, Skipped: 0\n"
        "[INFO] BUILD FAILURE\n"
    )
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": raw,
            "timed_out": False,
        }
    )
    assert snap.passed is False
    assert snap.total_tests == 42
    assert snap.failed_tests == 11
    assert snap.passed_tests == 31
    assert snap.failure_kind == "test_failure"
    response = build_test_run_tool_response(snap)
    assert "11 of 42 test(s) failed" in response["summary"]


UNITTEST_FAILED_ERRORS_OUTPUT = """\
======================================================================
ERROR: test_prony (tests.test_prony.TestProny.test_prony)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/tests/test_prony.py", line 26, in test_prony
    bp, ap = adsp.prony(x, 2, 2)
AttributeError: `np.mat` was removed in the NumPy 2.0 release.

----------------------------------------------------------------------
Ran 55 tests in 11.054s

FAILED (errors=2)
"""


def test_build_test_run_snapshot_unittest_failed_errors():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": UNITTEST_FAILED_ERRORS_OUTPUT,
            "timed_out": False,
        }
    )
    assert snap.total_tests == 55
    assert snap.failed_tests == 2
    assert snap.passed_tests == 53
    response = build_test_run_tool_response(snap)
    assert "2 of 55 test(s) failed" in response["summary"]


MAVEN_REACTOR_FAILURE_OUTPUT = """\
for rome-parent 0.0.0-SNAPSHOT:
[INFO]
[INFO] rome-parent ........................................ SUCCESS [  5.062 s]
[INFO] rome-utils ......................................... SUCCESS [  8.218 s]
[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 0
[INFO] rome ............................................... FAILURE [  7.564 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD FAILURE
[INFO] ------------------------------------------------------------------------
[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:2.12.4:test (default-test) on project rome: There are test failures.
"""


def test_build_test_run_snapshot_maven_reactor_failure_without_module_counts():
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": MAVEN_REACTOR_FAILURE_OUTPUT,
            "timed_out": False,
        }
    )
    assert snap.total_tests == 12
    assert snap.failed_tests == 1
    response = build_test_run_tool_response(snap)
    assert "failed" in response["summary"].lower()


def test_build_test_run_snapshot_maven_build_failure_no_surefire_line():
    raw = (
        "[INFO] rome ............................................... FAILURE [  2.930 s]\n"
        "[INFO] ------------------------------------------------------------------------\n"
        "[INFO] BUILD FAILURE\n"
        "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:2.12.4:test "
        "(default-test) on project rome: There are test failures.\n"
    )
    snap = build_test_run_snapshot(
        {
            "status": "success",
            "passed": False,
            "raw_output": raw,
            "timed_out": False,
        }
    )
    assert snap.total_tests == 0
    assert snap.failed_tests == 1
    response = build_test_run_tool_response(snap)
    assert "Maven build failed with test failures" in response["summary"]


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
    assert "ModuleNotFoundError" in response["output_tail"]


def test_parse_collection_failures_from_raw_extracts_import_error():
    failures = parse_collection_failures_from_raw(PYTEST_COLLECTION_FAILURE_OUTPUT)
    assert len(failures) >= 1
    assert any("compas.robots" in failure.error_message for failure in failures)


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


def test_run_patch_reviewer_budget_exceeded_is_advisory_when_tests_pass(monkeypatch):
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
        last_test=TestRunSnapshot(status="success", passed=True),
    )
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=0))
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    result = ctx.run_patch_reviewer()
    assert result["status"] == "error"
    assert result["error_code"] == "budget_exceeded"
    assert result["advisory"] is True
    assert result["tests_passed"] is True


def test_run_fixer_chains_apply_and_test(monkeypatch):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits())

    monkeypatch.setattr(
        "graph.orchestrator_tools.invoke_fixer",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "subagent": "fixer-agent",
            "patches": 2,
            "wave_id": 3,
        },
    )
    monkeypatch.setattr(
        "graph.orchestrator_tools.apply_and_test_proposed_batch",
        lambda _board: {
            "applied": 2,
            "failed": 0,
            "skipped": 0,
            "errors": [],
            "tests": {"passed": False, "total_tests": 5},
            "tests_passed": False,
        },
    )
    ctx = OrchestratorToolContext(board=board, tracker=tracker)
    result = ctx.run_fixer()
    assert result["patches"] == 2
    assert result["tests_passed"] is False
    assert result["apply"]["applied"] == 2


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

    monkeypatch.setattr("graph.orchestrator_tools.invoke_code_reviewer", _fail)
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
        def invoke(self, _inputs, _config):
            calls["count"] += 1
            if calls["count"] == 1:
                return {"messages": [AIMessage(content="not json at all")]}
            return {"structured_response": manifest}

    result = _invoke_agent_with_structured_repair(
        _FakeAgent(),
        initial_messages=[HumanMessage(content="task")],
        config={},
        schema=OccurrenceManifest,
        agent_name="code-reviewer-agent",
    )
    assert calls["count"] == 2
    assert result.coverage == "complete"


def test_invoke_agent_with_structured_repair_raises_after_failed_repair():
    class _FakeAgent:
        def invoke(self, _inputs, _config):
            return {"messages": [AIMessage(content="still not json")]}

    with pytest.raises(SubagentOutputError, match="after repair"):
        _invoke_agent_with_structured_repair(
            _FakeAgent(),
            initial_messages=[HumanMessage(content="task")],
            config={},
            schema=OccurrenceManifest,
            agent_name="code-reviewer-agent",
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
