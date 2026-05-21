"""Fixer Deep Agents CompiledSubAgent (propose → format ``ProposedPatchBatch``)."""

from __future__ import annotations

import json
from typing import Any

from deepagents.middleware.subagents import CompiledSubAgent

from graph.blackboard_utils import merge_proposed
from graph.subagent_results import parse_subagent_structured_output
from graph.subgraphs.fixer_graph import compile_fixer_graph
from models import Blackboard, ProposedPatchBatch
from utils.budget_tracker import BudgetTracker

FIXER_AGENT_NAME = "fixer-agent"


def build_fixer_compiled_subagent(
    budget_tracker: BudgetTracker | None = None,
) -> CompiledSubAgent:
    """CompiledSubAgent spec for ``create_deep_agent(..., subagents=[...])``."""
    return {
        "name": FIXER_AGENT_NAME,
        "description": (
            "Produces ProposedPatchBatch from OccurrenceManifest and knowledge notes. "
            "Does not apply patches or run tests — orchestrator reviews then applies."
        ),
        "runnable": compile_fixer_graph(budget_tracker),
    }


def build_fixer_task(board: Blackboard) -> str:
    """Task brief passed to ``task(name='fixer-agent', task=...)``."""
    spec = board.spec.model_dump(mode="json")
    manifest_payload: Any = None
    if board.manifest is not None:
        manifest_payload = board.manifest.model_dump(mode="json")
    prior_payload: Any = None
    if board.proposed is not None:
        prior_payload = board.proposed.model_dump(mode="json")
    last_test_payload: Any = None
    if board.last_test is not None:
        last_test_payload = board.last_test.model_dump(mode="json")
    knowledge_payload = [n.model_dump(mode="json") for n in board.knowledge]
    payload = {
        "migration_spec": spec,
        "occurrence_manifest": manifest_payload,
        "knowledge": knowledge_payload,
        "prior_proposed": prior_payload,
        "fixer_directives": board.fixer_directives,
        "last_test": last_test_payload,
        "wave_id": board.wave + 1,
    }
    return (
        "Propose migration patches; subgraph returns ProposedPatchBatch as structured_response.\n\n"
        f"{json.dumps(payload, indent=2, default=str)}"
    )


def apply_fixer_result(board: Blackboard, task_tool_content: str) -> ProposedPatchBatch:
    """Parse subagent JSON from a ``task`` ToolMessage and merge onto the blackboard."""
    batch = parse_subagent_structured_output(task_tool_content, ProposedPatchBatch)
    merge_proposed(board, batch)
    return batch
