import json
import os
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import StructuredTool
from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent

from models import ValidationReport
from models.pipeline_state import PipelineState
from system_prompts import migration_validator_system_prompt
from tools import execution, reporting
from utils import log_agent_actions

from .json_utils import extract_last_valid_json


def _make_chat_model(temperature: float = 0.0) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph validator port")
    return ChatOllama(
        model=model,
        temperature=temperature,
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
    )


def _coerce_message_text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
        return "\n".join(chunks)
    return str(content)


def _parse_validation_report_payload(payload: Any) -> ValidationReport:
    if isinstance(payload, ValidationReport):
        return payload
    if isinstance(payload, dict):
        return ValidationReport.model_validate(payload)
    if isinstance(payload, str):
        parsed = extract_last_valid_json(payload)
        if parsed:
            return ValidationReport.model_validate(parsed)
    raise ValueError("Could not parse ValidationReport payload")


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


_VALIDATOR_AGENT = create_react_agent(
    model=_make_chat_model(temperature=0.0),
    tools=_build_tools(),
    prompt=migration_validator_system_prompt,
    name="migration_validator_agent",
)


def validate_migration_node(state: PipelineState) -> dict[str, Any]:
    migration_spec_json = _to_prompt_json(state.migration_spec)
    migration_plan_json = _to_prompt_json(state.migration_plan)
    validation_report_json = _to_prompt_json(state.validation_report)
    user_message = (
        migration_validator_system_prompt
        .replace("{migration_spec}", migration_spec_json)
        .replace("{migration_plan}", migration_plan_json)
        .replace("{validation_report}", validation_report_json)
    )

    result = _VALIDATOR_AGENT.invoke({"messages": [{"role": "user", "content": user_message}]})
    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("migration_validator_agent", messages)

    report: ValidationReport | None = None
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            payload = extract_last_valid_json(_coerce_message_text(message))
            if payload:
                try:
                    report = _parse_validation_report_payload(payload)
                    break
                except Exception:
                    continue

    if report is None:
        raise ValueError("MigrationValidator port failed to produce ValidationReport")

    return {"validation_report": report}

