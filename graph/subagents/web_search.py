"""Web search Deep Agents subagent (ResearchDigest → blackboard knowledge)."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import StructuredTool

from graph.blackboard_utils import merge_research
from graph.subagent_results import parse_subagent_structured_output
from models import Blackboard, ResearchDigest
from system_prompts import web_search_system_prompt
from tools import knowledge, reporting

WEB_SEARCH_AGENT_NAME = "web-search-agent"


def web_search_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(knowledge.fetch_changelog),
        StructuredTool.from_function(knowledge.web_search),
        StructuredTool.from_function(reporting.append_report_section),
    ]


def build_web_search_subagent() -> dict[str, Any]:
    return {
        "name": WEB_SEARCH_AGENT_NAME,
        "description": (
            "Fetches changelogs and web guidance for upgraded packages. "
            "Returns ResearchDigest with ApiMigrationNote entries."
        ),
        "system_prompt": web_search_system_prompt,
        "tools": web_search_tools(),
        "response_format": ResearchDigest,
    }


def build_web_search_task(
    board: Blackboard,
    *,
    target_packages: list[str] | None = None,
    focus_apis: list[str] | None = None,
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
    }
    return (
        "Research breaking changes and migration patterns for the target packages. "
        "Return ResearchDigest.\n\n"
        f"{json.dumps(payload, indent=2, default=str)}"
    )


def apply_web_search_result(board: Blackboard, task_tool_content: str) -> ResearchDigest:
    digest = parse_subagent_structured_output(task_tool_content, ResearchDigest)
    merge_research(board, digest)
    return digest
