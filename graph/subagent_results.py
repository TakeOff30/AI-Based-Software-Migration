"""Parse structured JSON returned by Deep Agents subagent ``task`` tool messages."""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel

from utils.agent_utils import extract_last_valid_json

T = TypeVar("T", bound=BaseModel)

_ORCHESTRATOR_INSTRUCTIONS_HEADER = "Orchestrator instructions:"
_TASK_PAYLOAD_HEADER = "Task payload (JSON):"


def format_subagent_task_message(
    json_payload: str,
    orchestrator_instructions: str | None = None,
) -> str:
    """Build a two-part HumanMessage brief for subagent handoffs."""
    instructions = (orchestrator_instructions or "").strip()
    if not instructions:
        return json_payload
    return (
        f"{_ORCHESTRATOR_INSTRUCTIONS_HEADER}\n"
        f"{instructions}\n\n"
        f"{_TASK_PAYLOAD_HEADER}\n"
        f"{json_payload}"
    )


def parse_subagent_structured_output(content: str, schema: type[T]) -> T:
    """
    Deep Agents subagents with ``response_format`` return JSON in the task ToolMessage.

    Accepts raw JSON or JSON embedded in surrounding text (defensive for local models).
    """
    text = (content or "").strip()
    if not text:
        raise ValueError(f"Empty subagent output for {schema.__name__}")
    try:
        return schema.model_validate_json(text)
    except Exception:
        pass
    parsed = extract_last_valid_json(text)
    if parsed is None:
        raise ValueError(
            f"Could not parse {schema.__name__} from subagent output "
            f"(length={len(text)})."
        )
    return schema.model_validate(parsed)
