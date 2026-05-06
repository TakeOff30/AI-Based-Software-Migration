import json
import os
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_ollama import ChatOllama

from models import OccurrenceManifest
from models.pipeline_state import PipelineState
from system_prompts import code_retriever_system_prompt, manifest_formatter_system_prompt
from tools import filesystem, reporting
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
        raise ValueError("MODEL env var is required for LangGraph retriever port")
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


def _collect_findings(messages: list[BaseMessage]) -> dict[str, Any]:
    """Collect a compact findings payload for the formatter node.

    We intentionally pass only:
    - final_summary: model-authored high-level summary
    - essential_tool_outputs: high-signal raw evidence (not full trace)
    """
    final_summary = ""
    essential_tool_outputs: list[dict[str, Any]] = []

    def _to_json(content: Any) -> Any:
        if isinstance(content, str):
            try:
                return json.loads(content)
            except json.JSONDecodeError:
                return content
        return content

    def _trim_payload(tool_name: str, payload: Any) -> Any:
        if not isinstance(payload, dict):
            return payload

        if tool_name == "grep_pattern":
            matches = payload.get("matches") or []
            return {
                "status": payload.get("status"),
                "total_matches": payload.get("total_matches", len(matches)),
                # Keep only first few matches as grounding evidence.
                "matches": matches[:8],
            }

        if tool_name == "parse_ast_calls":
            call_sites = payload.get("call_sites") or []
            return {
                "status": payload.get("status"),
                "file_path": payload.get("file_path"),
                "total": payload.get("total", len(call_sites)),
                "call_sites": call_sites[:8],
            }

        if tool_name == "read_file":
            return {
                "status": payload.get("status"),
                "file_path": payload.get("file_path"),
                "returned_lines": payload.get("returned_lines"),
                "content": payload.get("content"),
            }

        if tool_name == "get_imports":
            return {
                "status": payload.get("status"),
                "file_path": payload.get("file_path"),
                "packages": payload.get("packages", []),
            }

        if tool_name == "list_files":
            return {
                "status": payload.get("status"),
                "directory": payload.get("directory"),
                "files_count": len(payload.get("files", [])),
                "directories_count": len(payload.get("directories", [])),
            }

        return payload

    ai_texts: list[str] = []
    for message in messages:
        if isinstance(message, AIMessage):
            text = _coerce_message_text(message).strip()
            if text:
                ai_texts.append(text)
        if isinstance(message, ToolMessage):
            tool_name = getattr(message, "name", "")
            if tool_name not in {
                "list_files",
                "get_imports",
                "grep_pattern",
                "parse_ast_calls",
                "read_file",
            }:
                continue

            payload = _to_json(getattr(message, "content", None))
            trimmed = _trim_payload(tool_name, payload)
            essential_tool_outputs.append({"name": tool_name, "content": trimmed})

    # Prefer explicit structured summary markers, but gracefully fall back.
    for text in reversed(ai_texts):
        if "search_summary" in text or "most_important_code_sections" in text:
            final_summary = text
            break
    if not final_summary and ai_texts:
        final_summary = ai_texts[-1]

    # Keep payload bounded: include only the latest high-signal evidence.
    essential_tool_outputs = essential_tool_outputs[-40:]
    return {
        "final_summary": final_summary,
        "essential_tool_outputs": essential_tool_outputs,
    }


def _build_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.list_files),
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(filesystem.get_imports),
        StructuredTool.from_function(filesystem.grep_pattern),
        StructuredTool.from_function(filesystem.parse_ast_calls),
        StructuredTool.from_function(reporting.append_report_section),
    ]


_RETRIEVER_AGENT = create_agent(
    model=_make_chat_model(temperature=0.1),
    tools=_build_tools(),
    system_prompt=code_retriever_system_prompt,
    name="code_retriever_agent",
)

_FORMATTER_MODEL = _make_chat_model(temperature=0.1)


def code_retriever_node(state: PipelineState) -> dict[str, Any]:
    """Worker node: runs the ReAct search loop and stores raw findings in state."""
    migration_spec = state.migration_spec.model_dump(mode="json")
    spec_json = json.dumps(migration_spec, indent=2, default=str)
    user_message = (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        "Begin retrieval now. Use the available read-only tools to find the "
        "most important migration-relevant occurrences. End with a structured "
        "summary containing: (1) search_summary and (2) "
        "most_important_code_sections with file_path, line_start, line_end, "
        "snippet, package_name, api_call, context_before, context_after, and "
        "a short importance reason for each section, plus (3) evidence_index. "
        "The downstream formatter node will convert this summary into the "
        "OccurrenceManifest."
    )

    started_at = log_agent_invoke_start(
        "code_retriever_agent",
        {
            "user_message_chars": len(user_message),
            "target_repo_path": migration_spec.get("target_repo_path"),
        },
    )
    try:
        result = _RETRIEVER_AGENT.invoke(
            {"messages": [{"role": "user", "content": user_message}]}
        )
        log_agent_invoke_end("code_retriever_agent", started_at, result)
    except Exception as exc:
        log_agent_invoke_error("code_retriever_agent", started_at, exc)
        raise

    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("code_retriever_agent", messages)

    findings = _collect_findings(messages)
    if not findings.get("final_summary"):
        raise ValueError(
            "CodeRetriever did not produce a final findings summary for manifest formatting."
        )
    return {"retriever_findings": findings}


def manifest_formatter_node(state: PipelineState) -> dict[str, Any]:
    """Formatter node: coerces retriever findings into a validated `OccurrenceManifest`."""
    findings = state.retriever_findings or {}
    manifest = coerce_structured_output(
        model=_FORMATTER_MODEL,
        schema=OccurrenceManifest,
        system_prompt=manifest_formatter_system_prompt,
        findings=findings,
        formatter_name="manifest_formatter_agent",
    )
    log_structured_output("manifest_formatter_agent", manifest)
    return {"occurrence_manifest": manifest}
