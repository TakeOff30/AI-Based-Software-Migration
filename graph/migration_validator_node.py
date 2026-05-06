import json
import os
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import BaseMessage
from langchain_core.tools import StructuredTool
from langchain_ollama import ChatOllama

from models import ValidationReport
from models.pipeline_state import PipelineState
from system_prompts import migration_validator_system_prompt
from tools import execution, reporting
from utils import (
    log_agent_actions,
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
    log_structured_output,
)


def _make_chat_model(temperature: float = 0.0) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph validator port")
    return ChatOllama(
        model=model,
        temperature=temperature,
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "8192")),
    )


def _to_prompt_json(value: Any) -> str:
    if value is None:
        return "null"
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str)


def _build_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(execution.run_tests),
        StructuredTool.from_function(execution.run_command),
        StructuredTool.from_function(reporting.append_report_section),
        StructuredTool.from_function(reporting.save_report),
    ]


_VALIDATOR_AGENT = create_agent(
    model=_make_chat_model(temperature=0.0),
    tools=_build_tools(),
    system_prompt=migration_validator_system_prompt,
    response_format=ValidationReport,
    name="migration_validator_agent",
)


def validate_migration_node(state: PipelineState) -> dict[str, Any]:
    """ReAct validator with `response_format=ValidationReport` for structured output."""
    user_message = (
        "Migration Specification:\n"
        f"{_to_prompt_json(state.migration_spec)}\n\n"
        "Current MigrationPlan:\n"
        f"{_to_prompt_json(state.migration_plan)}\n\n"
        "Previous ValidationReport (null on first run):\n"
        f"{_to_prompt_json(state.validation_report)}\n\n"
        "Run the test command, parse failures, and emit a ValidationReport. "
        "The ValidationReport schema is enforced structurally — you do not "
        "need to format JSON yourself."
    )

    started_at = log_agent_invoke_start(
        "migration_validator_agent",
        {"user_message_chars": len(user_message)},
    )
    try:
        result = _VALIDATOR_AGENT.invoke(
            {"messages": [{"role": "user", "content": user_message}]}
        )
        log_agent_invoke_end("migration_validator_agent", started_at, result)
    except Exception as exc:
        log_agent_invoke_error("migration_validator_agent", started_at, exc)
        raise

    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("migration_validator_agent", messages)

    structured = result.get("structured_response")
    if structured is None:
        raise ValueError(
            "MigrationValidator did not return a structured_response. "
            "Check that the agent model supports response_format."
        )
    if not isinstance(structured, ValidationReport):
        structured = ValidationReport.model_validate(structured)

    log_structured_output("migration_validator_agent", structured)
    return {"validation_report": structured}
