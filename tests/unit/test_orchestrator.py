import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from graph.blackboard_sync import sync_blackboard_from_messages
from graph.deep_orchestrator import derive_migration_outcome
from graph.utils import proposed_batch_to_migration_plan
from graph.subagents.code_reviewer import CODE_REVIEWER_AGENT_NAME
from models import (
    Blackboard,
    OccurrenceManifest,
    PatchReview,
    ProposedPatch,
    ProposedPatchBatch,
)
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec


def test_proposed_batch_to_migration_plan_maps_occurrence_ids():
    batch = ProposedPatchBatch(
        patches=[
            ProposedPatch(
                file_path="/tmp/t.py",
                unified_diff="---\n+++",
                occurrence_ids=["t.py:1"],
                rationale="fix",
            )
        ],
        wave_id=2,
        api_mappings={"old": "new"},
    )
    plan = proposed_batch_to_migration_plan(batch)
    assert plan.iteration == 2
    assert plan.patches[0].occurrences_addressed == ["t.py:1"]
    assert plan.api_mappings == {"old": "new"}


def test_sync_blackboard_from_task_messages_merges_manifest():
    board = Blackboard(spec=minimal_migration_spec())
    manifest_json = json.dumps(
        {
            "occurrences": [],
            "search_summary": "done",
            "empty": True,
            "coverage": "complete",
            "uncovered_packages": [],
        }
    )
    messages = [
        HumanMessage(content="start"),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "task",
                    "id": "tc1",
                    "args": {
                        "description": "review",
                        "subagent_type": CODE_REVIEWER_AGENT_NAME,
                    },
                }
            ],
        ),
        ToolMessage(content=manifest_json, tool_call_id="tc1", name="task"),
    ]
    sync_blackboard_from_messages(board, messages)
    assert board.manifest is not None
    assert board.manifest.coverage == "complete"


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
