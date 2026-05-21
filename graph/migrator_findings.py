"""Collect ``compute_diff`` tool outputs from fixer migrator message history."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage

from utils.agent_utils import serialize_tool_message


def to_prompt_json(value: Any) -> str:
    if value is None:
        return "null"
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str)


def collect_migrator_findings(messages: list[BaseMessage]) -> dict[str, Any]:
    essential_tool_outputs: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            serialized = serialize_tool_message(message)
            name = serialized.get("name")
            content = serialized.get("content", {})
            if not isinstance(content, dict):
                continue
            if name == "compute_diff":
                unified_diff = content.get("unified_diff")
                essential_tool_outputs.append(
                    {
                        "name": name,
                        "content": {
                            "status": content.get("status"),
                            "file_path": content.get("file_path"),
                            "has_changes": content.get("has_changes"),
                            "unified_diff": unified_diff,
                            "diff": unified_diff or content.get("diff"),
                            "lines_added": content.get("lines_added"),
                            "lines_removed": content.get("lines_removed"),
                            "error": content.get("error"),
                        },
                    }
                )
    essential_tool_outputs = essential_tool_outputs[-24:]
    return {
        "essential_tool_outputs": essential_tool_outputs,
        "final_summary": (
            f"Collected {len(essential_tool_outputs)} compute_diff tool outputs from fixer migrator."
        ),
    }
