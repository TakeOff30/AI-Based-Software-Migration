import json
import os
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool, tool
from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent

from models import MigrationPlan
from models.pipeline_state import PipelineState
from .json_utils import extract_last_valid_json
from tools import filesystem, knowledge, diff_tools, reporting
from system_prompts import code_migrator_system_prompt, migration_plan_formatter_system_prompt
from utils import log_agent_actions



def _make_chat_model(temperature: float = 0.1) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph migrator port")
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

def _parse_migration_plan_payload(payload: Any) -> MigrationPlan:
    if isinstance(payload, MigrationPlan):
        return payload
    if isinstance(payload, dict):
        return MigrationPlan.model_validate(payload)
    if isinstance(payload, str):
        parsed = extract_last_valid_json(payload)
        if parsed:
            return MigrationPlan.model_validate(parsed)
    raise ValueError("Could not parse MigrationPlan payload from formatter")


def _to_prompt_json(value: Any) -> str:
    if value is None:
        return "null"
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str)

def _build_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(knowledge.fetch_changelog),
        StructuredTool.from_function(knowledge.web_search),
        StructuredTool.from_function(diff_tools.compute_diff),
        StructuredTool.from_function(reporting.append_report_section),
    ]

_FORMATTER_MODEL = _make_chat_model(temperature=0.1)

@tool
def migration_plan_formatter_agent(patch_generation_results: str) -> dict[str, Any]:
    """Format CodeMigrator output into a validated MigrationPlan payload."""
    migration_formatter_prompt = (
        f"{migration_plan_formatter_system_prompt}\n\n"
        f"Input from CodeMigrator:\n{patch_generation_results}\n"
    )
    response = _FORMATTER_MODEL.invoke(migration_formatter_prompt)
    response_text = _coerce_message_text(response)
    parsed = extract_last_valid_json(response_text)
    if not parsed:
        return {"status": "error", "message": "Formatter returned non-JSON output", "raw": response_text}

    plan = _parse_migration_plan_payload(parsed)
    return {
        "status": "success",
        "migration_plan": plan.model_dump(mode="json"),
    }

_CODE_MIGRATOR_AGENT = create_react_agent(
    model=_make_chat_model(temperature=0.1),
    tools=_build_tools() + [migration_plan_formatter_agent],
    prompt=code_migrator_system_prompt,
    name="code_migrator_agent"
)

def migrate_code_node(state: PipelineState):
    spec_json = _to_prompt_json(state.migration_spec)
    manifest_json = _to_prompt_json(state.occurrence_manifest)
    migration_plan_json = _to_prompt_json(state.migration_plan)
    validation_json = _to_prompt_json(state.validation_report)
    user_message = (
        code_migrator_system_prompt
        .replace("{occurrence_manifest}", manifest_json)
        .replace("{migration_plan}", migration_plan_json)
        .replace("{validation_report}", validation_json)
        .replace("{migration_spec}", spec_json)
    )

    result = _CODE_MIGRATOR_AGENT.invoke(
        {"messages": [{"role": "user", "content": user_message}]}
    )
    
    messages = result.get("messages", [])
    log_agent_actions("code_migrator_agent", messages)
    plan: MigrationPlan | None = None

    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.name == "migration_plan_formatter_agent":
            payload = extract_last_valid_json(_coerce_message_text(message))
            if payload and payload.get("status") == "success":
                plan = _parse_migration_plan_payload(payload.get("migration_plan"))
                break

    # Fallback: parse the last assistant message as MigrationPlan JSON.
    if plan is None:
        for message in reversed(messages):
            if isinstance(message, AIMessage):
                payload = extract_last_valid_json(_coerce_message_text(message))
                if payload:
                    plan = _parse_migration_plan_payload(payload)
                    break

    if plan is None:
        raise ValueError("CodeMigrator port failed to produce MigrationPlan")

    return {"migration_plan": plan}
    

