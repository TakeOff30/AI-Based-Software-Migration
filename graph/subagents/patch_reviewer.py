"""Patch reviewer Deep Agents subagent (PatchReview before deterministic apply)."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import StructuredTool

from graph.blackboard_utils import merge_patch_review
from graph.subagent_results import parse_subagent_structured_output
from models import Blackboard, PatchReview
from system_prompts import patch_reviewer_system_prompt
from tools import filesystem

PATCH_REVIEWER_AGENT_NAME = "patch-reviewer-agent"


def patch_reviewer_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(filesystem.grep_pattern),
    ]


def build_patch_reviewer_subagent() -> dict[str, Any]:
    return {
        "name": PATCH_REVIEWER_AGENT_NAME,
        "description": (
            "Reviews proposed patches against the occurrence manifest for scope and "
            "precision. Returns PatchReview with approve/revise/abort batch_decision."
        ),
        "system_prompt": patch_reviewer_system_prompt,
        "tools": patch_reviewer_tools(),
        "response_format": PatchReview,
    }


def build_patch_reviewer_task(board: Blackboard) -> str:
    if board.proposed is None:
        raise ValueError("patch_reviewer requires proposed patches on the blackboard")
    payload = {
        "migration_spec": board.spec.model_dump(mode="json"),
        "occurrence_manifest": (
            board.manifest.model_dump(mode="json") if board.manifest else None
        ),
        "knowledge": [n.model_dump(mode="json") for n in board.knowledge],
        "proposed": board.proposed.model_dump(mode="json"),
    }
    return (
        "Review the proposed patch batch for scope and precision. Return PatchReview.\n\n"
        f"{json.dumps(payload, indent=2, default=str)}"
    )


def apply_patch_reviewer_result(board: Blackboard, task_tool_content: str) -> PatchReview:
    review = parse_subagent_structured_output(task_tool_content, PatchReview)
    merge_patch_review(board, review)
    return review
