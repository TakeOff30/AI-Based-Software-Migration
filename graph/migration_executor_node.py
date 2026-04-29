import json
import os
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool, tool
from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent

from models import ExecutionReport
from models.pipeline_state import PipelineState
from system_prompts import (
    execution_report_formatter_system_prompt,
    migration_executor_system_prompt,
)
from tools import diff_tools, reporting, write_tools
from utils import log_agent_actions

from .json_utils import extract_last_valid_json


def _make_chat_model(temperature: float = 0.0) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph executor port")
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


def _parse_execution_report_payload(payload: Any) -> ExecutionReport:
    if isinstance(payload, ExecutionReport):
        return payload
    if isinstance(payload, dict):
        return ExecutionReport.model_validate(payload)
    if isinstance(payload, str):
        parsed = extract_last_valid_json(payload)
        if parsed:
            return ExecutionReport.model_validate(parsed)
    raise ValueError("Could not parse ExecutionReport payload from formatter")


def _to_prompt_json(value: Any) -> str:
    if value is None:
        return "null"
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str)


def _build_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(write_tools.ensure_directory),
        StructuredTool.from_function(write_tools.write_file),
        StructuredTool.from_function(write_tools.copy_file),
        StructuredTool.from_function(diff_tools.apply_diff),
        StructuredTool.from_function(reporting.append_report_section),
    ]


_FORMATTER_MODEL = _make_chat_model(temperature=0.1)


@tool
def execution_report_formatter_agent(write_results: str) -> dict[str, Any]:
    """Format executor write results into a validated ExecutionReport payload."""
    formatter_prompt = (
        f"{execution_report_formatter_system_prompt}\n\n"
        f"Input from MigrationExecutor:\n{write_results}\n"
    )
    response = _FORMATTER_MODEL.invoke(formatter_prompt)
    response_text = _coerce_message_text(response)
    parsed = extract_last_valid_json(response_text)
    if not parsed:
        return {
            "status": "error",
            "message": "formatter returned non-JSON output",
            "raw": response_text,
        }

    report = _parse_execution_report_payload(parsed)
    return {
        "status": "success",
        "execution_report": report.model_dump(mode="json"),
    }


_EXECUTOR_AGENT = create_react_agent(
    model=_make_chat_model(temperature=0.0),
    tools=_build_tools() + [execution_report_formatter_agent],
    prompt=migration_executor_system_prompt,
    name="migration_executor_agent",
)


def execute_migration_node(state: PipelineState) -> dict[str, Any]:
    migration_plan_json = _to_prompt_json(state.migration_plan)
    migration_spec_json = _to_prompt_json(state.migration_spec)
    user_message = (
        migration_executor_system_prompt
        .replace("{migration_plan}", migration_plan_json)
        .replace("{migration_spec}", migration_spec_json)
    )

    result = _EXECUTOR_AGENT.invoke({"messages": [{"role": "user", "content": user_message}]})
    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("migration_executor_agent", messages)

    execution_report: ExecutionReport | None = None
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.name == "execution_report_formatter_agent":
            payload = extract_last_valid_json(_coerce_message_text(message))
            if payload and payload.get("status") == "success":
                execution_report = _parse_execution_report_payload(payload.get("execution_report"))
                break

    if execution_report is None:
        for message in reversed(messages):
            if isinstance(message, AIMessage):
                payload = extract_last_valid_json(_coerce_message_text(message))
                if payload:
                    execution_report = _parse_execution_report_payload(payload)
                    break

    if execution_report is None:
        raise ValueError("MigrationExecutor port failed to produce ExecutionReport")

    return {"execution_report": execution_report}

