import json
import os
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool, tool
from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent

from models import OccurrenceManifest
from models.pipeline_state import PipelineState
from system_prompts import code_retriever_system_prompt, manifest_formatter_system_prompt
from tools import filesystem, reporting
from utils import log_agent_actions

from .json_utils import extract_last_valid_json


def _make_chat_model(temperature: float = 0.1) -> ChatOllama:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph retriever port")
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


def _parse_manifest_payload(payload: Any) -> OccurrenceManifest:
    if isinstance(payload, OccurrenceManifest):
        return payload
    if isinstance(payload, dict):
        return OccurrenceManifest.model_validate(payload)
    if isinstance(payload, str):
        parsed = extract_last_valid_json(payload)
        if parsed:
            return OccurrenceManifest.model_validate(parsed)
    raise ValueError("Could not parse OccurrenceManifest payload from formatter")


def _build_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.list_files),
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(filesystem.get_imports),
        StructuredTool.from_function(filesystem.grep_pattern),
        StructuredTool.from_function(filesystem.parse_ast_calls),
        StructuredTool.from_function(reporting.append_report_section),
    ]


_FORMATTER_MODEL = _make_chat_model(temperature=0.1)


@tool
def manifest_formatter_agent(search_results: str) -> dict[str, Any]:
    """
    Convert search results into a valid OccurrenceManifest JSON object.
    """
    formatter_prompt = (
        f"{manifest_formatter_system_prompt}\n\n"
        f"Input from CodeRetriever:\n{search_results}\n"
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

    manifest = OccurrenceManifest.model_validate(parsed)
    return {
        "status": "success",
        "occurrence_manifest": manifest.model_dump(mode="json"),
    }


_RETRIEVER_AGENT = create_react_agent(
    model=_make_chat_model(temperature=0.1),
    tools=_build_tools() + [manifest_formatter_agent],
    prompt=code_retriever_system_prompt,
    name="code_retriever_agent",
)


def code_retriever_node(state: PipelineState) -> dict[str, Any]:
    migration_spec = state.migration_spec.model_dump(mode="json")
    spec_json = json.dumps(migration_spec, indent=2, default=str)
    user_message = code_retriever_system_prompt.replace("{migration_spec}", spec_json)

    result = _RETRIEVER_AGENT.invoke(
        {"messages": [{"role": "user", "content": user_message}]}
    )
    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("code_retriever_agent", messages)

    manifest: OccurrenceManifest | None = None
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.name == "manifest_formatter_agent":
            payload = extract_last_valid_json(_coerce_message_text(message))
            if payload and payload.get("status") == "success":
                manifest = _parse_manifest_payload(payload.get("occurrence_manifest"))
                break

    # Fallback: parse the last assistant message as OccurrenceManifest JSON.
    if manifest is None:
        for message in reversed(messages):
            if isinstance(message, AIMessage):
                payload = extract_last_valid_json(_coerce_message_text(message))
                if payload:
                    manifest = _parse_manifest_payload(payload)
                    break

    if manifest is None:
        raise ValueError("CodeRetriever port failed to produce OccurrenceManifest")

    return {"occurrence_manifest": manifest}

