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
