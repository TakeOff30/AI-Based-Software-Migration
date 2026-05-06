import json
import os
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_ollama import ChatOllama

from models import MigrationPlan
from models.pipeline_state import PipelineState
from system_prompts import code_migrator_system_prompt, migration_plan_formatter_system_prompt
from tools import diff_tools, filesystem, knowledge, reporting
from utils import (
    log_agent_actions,
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
    log_structured_output,
)

from .structured_output import coerce_structured_output


def _make_chat_model(temperature: float = 0.1) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph migrator port")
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
    essential_tool_outputs: list[dict[str, Any]] = []
    final_summary = ""
    ai_texts: list[str] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            serialized = _serialize_tool_message(message)
            tool_outputs.append(serialized)
            name = serialized.get("name")
            content = serialized.get("content", {})
            if not isinstance(content, dict):
                continue

            # Keep only high-signal tool outputs needed by the formatter.
            if name == "compute_diff":
                essential_tool_outputs.append(
                    {
                        "name": name,
                        "content": {
                            "status": content.get("status"),
                            "file_path": content.get("file_path"),
                            "has_changes": content.get("has_changes"),
                            "diff": content.get("diff"),
                            "lines_added": content.get("lines_added"),
                            "lines_removed": content.get("lines_removed"),
                        },
                    }
                )
            elif name == "read_file":
                essential_tool_outputs.append(
                    {
                        "name": name,
                        "content": {
                            "status": content.get("status"),
                            "file_path": content.get("file_path"),
                            "returned_lines": content.get("returned_lines"),
                        },
                    }
                )
            elif name in {"fetch_changelog", "web_search"}:
                essential_tool_outputs.append(
                    {
                        "name": name,
                        "content": {
                            "status": content.get("status"),
                            "package": content.get("package"),
                            "from_version": content.get("from_version"),
                            "to_version": content.get("to_version"),
                            "content_available": content.get("content_available"),
                        },
                    }
                )
        elif isinstance(message, AIMessage):
            text = _coerce_message_text(message).strip()
            if text:
                ai_texts.append(text)

    # Bound payload size so formatter gets concise context.
    essential_tool_outputs = essential_tool_outputs[-40:]
    for text in reversed(ai_texts):
        if "FINAL_PATCH_SUMMARY" in text:
            final_summary = text
            break
    if not final_summary and ai_texts:
        final_summary = ai_texts[-1]
    return {
        "tool_outputs": tool_outputs,
        "essential_tool_outputs": essential_tool_outputs,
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
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(knowledge.fetch_changelog),
        StructuredTool.from_function(knowledge.web_search),
        StructuredTool.from_function(diff_tools.compute_diff),
        StructuredTool.from_function(reporting.append_report_section),
    ]


_CODE_MIGRATOR_AGENT = create_agent(
    model=_make_chat_model(temperature=0.1),
    tools=_build_tools(),
    system_prompt=code_migrator_system_prompt,
    name="code_migrator_agent",
)

_FORMATTER_MODEL = _make_chat_model(temperature=0.1)


def migrate_code_node(state: PipelineState) -> dict[str, Any]:
    """Worker node: runs the migration ReAct loop and stores findings in state."""
    spec_json = _to_prompt_json(state.migration_spec)
    manifest_json = _to_prompt_json(state.occurrence_manifest)
    migration_plan_json = _to_prompt_json(state.migration_plan)
    validation_json = _to_prompt_json(state.validation_report)

    user_message = (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        "OccurrenceManifest:\n"
        f"{manifest_json}\n\n"
        "Previous MigrationPlan (null on first run):\n"
        f"{migration_plan_json}\n\n"
        "Previous ValidationReport (null on first run):\n"
        f"{validation_json}\n\n"
        "Follow the CodeMigrator procedure end-to-end. After computing every "
        "diff, return a final assistant message that starts with "
        "'FINAL_PATCH_SUMMARY' and lists, for each file: "
        "absolute file_path, complete new_content, unified_diff, occurrences "
        "addressed, rationale, iteration number, and the cumulative "
        "api_mappings. The downstream formatter node will produce the final "
        "MigrationPlan."
    )

    started_at = log_agent_invoke_start(
        "code_migrator_agent",
        {"user_message_chars": len(user_message)},
    )
    try:
        result = _CODE_MIGRATOR_AGENT.invoke(
            {"messages": [{"role": "user", "content": user_message}]}
        )
        log_agent_invoke_end("code_migrator_agent", started_at, result)
    except Exception as exc:
        log_agent_invoke_error("code_migrator_agent", started_at, exc)
        raise

    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("code_migrator_agent", messages)

    findings = _collect_findings(messages)
    if not findings.get("final_summary"):
        raise ValueError(
            "CodeMigrator did not produce FINAL_PATCH_SUMMARY for formatter input."
        )
    return {"migrator_findings": findings}


def migration_plan_formatter_node(state: PipelineState) -> dict[str, Any]:
    """Formatter node: coerces migrator findings into a validated `MigrationPlan`."""
    findings = state.migrator_findings or {}
    plan = coerce_structured_output(
        model=_FORMATTER_MODEL,
        schema=MigrationPlan,
        system_prompt=migration_plan_formatter_system_prompt,
        findings=findings,
        formatter_name="migration_plan_formatter_agent",
    )
    log_structured_output("migration_plan_formatter_agent", plan)
    return {"migration_plan": plan}
