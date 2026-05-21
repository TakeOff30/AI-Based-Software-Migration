"""Merge ``task`` tool results from orchestrator message history onto the blackboard."""

from __future__ import annotations

import json
import logging

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from graph.subagents.code_reviewer import (
    CODE_REVIEWER_AGENT_NAME,
    apply_code_reviewer_result,
)
from graph.subagents.fixer import FIXER_AGENT_NAME, apply_fixer_result
from graph.subagents.patch_reviewer import (
    PATCH_REVIEWER_AGENT_NAME,
    apply_patch_reviewer_result,
)
from graph.subagents.web_search import WEB_SEARCH_AGENT_NAME, apply_web_search_result
from models import Blackboard
from utils import log_structured_output, log_write

logger = logging.getLogger(__name__)

_APPLIERS = {
    CODE_REVIEWER_AGENT_NAME: apply_code_reviewer_result,
    WEB_SEARCH_AGENT_NAME: apply_web_search_result,
    FIXER_AGENT_NAME: apply_fixer_result,
    PATCH_REVIEWER_AGENT_NAME: apply_patch_reviewer_result,
}


def _tool_content_str(message: ToolMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return json.dumps(content)
    return str(content)


def sync_blackboard_from_messages(board: Blackboard, messages: list[BaseMessage]) -> None:
    """Apply structured subagent outputs from completed ``task`` tool calls."""
    pending: dict[str, str] = {}
    for message in messages:
        if isinstance(message, AIMessage):
            for tool_call in message.tool_calls or []:
                if tool_call.get("name") != "task":
                    continue
                args = tool_call.get("args") or {}
                subagent_type = args.get("subagent_type")
                if isinstance(subagent_type, str) and tool_call.get("id"):
                    pending[tool_call["id"]] = subagent_type
        elif isinstance(message, ToolMessage):
            subagent_type = pending.pop(message.tool_call_id, None)
            if not subagent_type:
                continue
            applier = _APPLIERS.get(subagent_type)
            if applier is None:
                logger.debug("No blackboard applier for subagent %s", subagent_type)
                continue
            try:
                parsed = applier(board, _tool_content_str(message))
                log_write(f"  [handoff:{subagent_type}] RESULT merged onto blackboard")
                if parsed is not None and hasattr(parsed, "model_dump"):
                    log_structured_output(subagent_type, parsed)
            except Exception as exc:
                logger.warning(
                    "Failed to merge task result from %s onto blackboard: %s",
                    subagent_type,
                    exc,
                )
