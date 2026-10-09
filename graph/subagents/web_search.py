"""Web search Deep Agents subagent (ResearchDigest → blackboard knowledge)."""

from __future__ import annotations

import json
import os
from typing import Any

from langchain_core.tools import StructuredTool

from graph.blackboard_utils import merge_research
from graph.subagent_results import parse_subagent_structured_output
from models import Blackboard, ResearchDigest
from system_prompts import web_search_system_prompt
from tools import knowledge

_DEFAULT_NUM_PREDICT = 4096


def web_search_num_predict() -> int | None:
    """Max generated tokens for web-search-agent LLM calls (``WEB_SEARCH_NUM_PREDICT``).

    A runaway generation on a slow endpoint once produced 31k tokens in one
    web-search turn and stalled the task past its deadline; the cap ends it.
    """
    raw = os.getenv("WEB_SEARCH_NUM_PREDICT", str(_DEFAULT_NUM_PREDICT)).strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    return int(raw)

WEB_SEARCH_AGENT_NAME = "web-search-agent"


def web_search_tools(migration_type: str) -> list[StructuredTool]:
    """A substitution has no version range to look up, so no changelog tool.

    Offered `fetch_changelog` on tweepy, Gemini filled one turn with 757 changelog calls on
    invented version pairs and the provider failed the turn as a malformed call.
    """
    tools = [StructuredTool.from_function(knowledge.web_search), StructuredTool.from_function(knowledge.read_page)]
    if migration_type == "version":
        tools.insert(0, StructuredTool.from_function(knowledge.fetch_changelog))
    return tools


def build_web_search_subagent(migration_type: str) -> dict[str, Any]:
    return {
        "name": WEB_SEARCH_AGENT_NAME,
        "description": (
            "Fetches changelogs and web guidance for upgraded packages. "
            "Returns ResearchDigest with ApiMigrationNote entries."
        ),
        "system_prompt": web_search_system_prompt,
        "tools": web_search_tools(migration_type),
        "response_format": ResearchDigest,
    }


def build_web_search_task(
    board: Blackboard,
    *,
    target_packages: list[str] | None = None,
    focus_apis: list[str] | None = None,
    orchestrator_instructions: str | None = None,
) -> str:
    spec = board.spec.model_dump(mode="json")
    packages = target_packages or sorted(board.spec.sbom_diff.all_changed_packages)
    if board.manifest is not None and not target_packages:
        packages = list(
            dict.fromkeys([*packages, *board.manifest.uncovered_packages])
        )
    payload = {
        "migration_spec": spec,
        "target_packages": packages,
        "focus_apis": focus_apis or [],
        "existing_knowledge": [n.model_dump(mode="json") for n in board.knowledge],
        "manifest_packages_found": (
            board.manifest.packages_found if board.manifest else {}
        ),
        "orchestrator_instructions": orchestrator_instructions,
    }
    return json.dumps(payload, indent=2, default=str)


def apply_web_search_result(board: Blackboard, task_tool_content: str) -> ResearchDigest:
    digest = parse_subagent_structured_output(task_tool_content, ResearchDigest)
    merge_research(board, digest)
    return digest
