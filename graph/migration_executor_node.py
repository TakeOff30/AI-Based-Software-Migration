import json
import os
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_ollama import ChatOllama

from models.pipeline_state import PipelineState
from system_prompts import migration_executor_system_prompt
from tools import diff_tools, reporting, write_tools
from utils import (
    log_agent_actions,
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
)


def _make_chat_model(temperature: float = 0.0) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph executor port")
    return ChatOllama(
        model=model,
        temperature=temperature,
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "8192")),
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


def _serialize_tool_message(message: ToolMessage) -> dict[str, Any]:
    content = message.content
    if isinstance(content, (dict, list)):
        return {"name": message.name, "content": content}
    if isinstance(content, str):
        try:
            return {"name": message.name, "content": json.loads(content)}
        except json.JSONDecodeError:
            return {"name": message.name, "content": content}
    return {"name": message.name, "content": str(content)}


def _collect_findings(messages: list[BaseMessage]) -> dict[str, Any]:
    tool_outputs: list[dict[str, Any]] = []
    final_summary = ""
    ai_texts: list[str] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            tool_outputs.append(_serialize_tool_message(message))
        elif isinstance(message, AIMessage):
            text = _coerce_message_text(message).strip()
            if text:
                ai_texts.append(text)
    for text in reversed(ai_texts):
        if "FINAL_EXECUTION_SUMMARY" in text:
            final_summary = text
            break
    if not final_summary and ai_texts:
        final_summary = ai_texts[-1]
    return {
        "tool_outputs": tool_outputs,
        "final_summary": final_summary,
    }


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


_EXECUTOR_AGENT = create_agent(
    model=_make_chat_model(temperature=0.0),
    tools=_build_tools(),
    system_prompt=migration_executor_system_prompt,
    name="migration_executor_agent",
)

def execute_migration_node(state: PipelineState) -> dict[str, Any]:
    """Worker node: runs the executor ReAct loop and stores findings in state."""
    migration_plan_json = _to_prompt_json(state.migration_plan)
    migration_spec_json = _to_prompt_json(state.migration_spec)

    user_message = (
        "Migration Specification:\n"
        f"{migration_spec_json}\n\n"
        "MigrationPlan:\n"
        f"{migration_plan_json}\n\n"
        "Apply every patch in the plan to disk using the available write/diff "
        "tools. After all patches are written, return a final assistant message "
        "starting with 'FINAL_EXECUTION_SUMMARY' and summarising every "
        "PatchResult (file_path, status, diff applied, error if any)."
    )

    started_at = log_agent_invoke_start(
        "migration_executor_agent",
        {"user_message_chars": len(user_message)},
    )
    try:
        result = _EXECUTOR_AGENT.invoke(
            {"messages": [{"role": "user", "content": user_message}]}
        )
        log_agent_invoke_end("migration_executor_agent", started_at, result)
    except Exception as exc:
        log_agent_invoke_error("migration_executor_agent", started_at, exc)
        raise

    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("migration_executor_agent", messages)

    findings = _collect_findings(messages)
    if not findings.get("final_summary"):
        raise ValueError(
            "MigrationExecutor did not produce FINAL_EXECUTION_SUMMARY."
        )
    return {"executor_findings": findings}
