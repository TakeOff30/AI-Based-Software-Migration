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


def _tool_payload(message: ToolMessage) -> dict[str, Any] | None:
    raw = getattr(message, "content", None)
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _format_get_imports_block(payload: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    fp = payload.get("file_path")
    if fp:
        lines.append(f"  file_path: {fp}")
    pkgs = payload.get("packages")
    if isinstance(pkgs, list) and pkgs:
        lines.append(f"  packages: {', '.join(str(p) for p in pkgs)}")
    imports = payload.get("imports") or []
    if isinstance(imports, list) and imports:
        lines.append("  import statements:")
        for row in imports[:50]:
            if isinstance(row, dict) and isinstance(row.get("statement"), str):
                lines.append(f"    - {row['statement']}")
    return lines


def _format_grep_block(payload: dict[str, Any], max_matches: int) -> tuple[list[str], int]:
    lines: list[str] = []
    matches = payload.get("matches") or []
    total = payload.get("total_matches")
    if not isinstance(matches, list):
        return lines, 0
    lines.append(f"  total_matches: {total if isinstance(total, int) else len(matches)}")
    shown = 0
    for m in matches:
        if shown >= max_matches:
            break
        if not isinstance(m, dict):
            continue
        relpath = m.get("file_path", "?")
        line_no = int(m.get("line_number", 0)) + 1
        content_lines = str(m.get("line_content", "")).strip().replace("\n", " ")
        lines.append(f"    - {relpath}:{line_no} | {content_lines[:240]}")
        shown += 1
    return lines, shown


def _format_list_files_block(payload: dict[str, Any], max_files: int = 48) -> list[str]:
    lines: list[str] = []
    if payload.get("directory"):
        lines.append(f"  directory: {payload['directory']}")
    files = payload.get("files") or []
    dirs = payload.get("directories") or []
    if isinstance(files, list):
        lines.append(f"  files ({len(files)}):")
        for f in files[:max_files]:
            lines.append(f"    - {f}")
        if len(files) > max_files:
            lines.append(f"    … ({len(files) - max_files} more)")
    if isinstance(dirs, list) and dirs:
        lines.append(f"  directories ({len(dirs)}):")
        for d in dirs[:24]:
            lines.append(f"    - {d}")
    return lines


def _format_parse_ast_calls_block(payload: dict[str, Any], max_sites: int = 16) -> list[str]:
    lines: list[str] = []
    fp = payload.get("file_path")
    if fp:
        lines.append(f"  file_path: {fp}")
    sites = payload.get("call_sites") or []
    total = payload.get("total")
    if isinstance(total, int):
        lines.append(f"  total: {total}")
    if isinstance(sites, list):
        lines.append("  call_sites:")
        for site in sites[:max_sites]:
            if not isinstance(site, dict):
                continue
            ln = site.get("line", "?")
            expr = str(site.get("expression", "")).strip().replace("\n", " ")
            lines.append(f"    - line {ln}: {expr[:240]}")
    return lines


def _format_read_file_block(payload: dict[str, Any], max_lines: int = 72) -> list[str]:
    lines: list[str] = []
    fp = payload.get("file_path")
    if fp:
        lines.append(f"  file_path: {fp}")
    rl = payload.get("returned_lines")
    if rl is not None:
        lines.append(f"  returned_lines: {rl}")
    content = payload.get("content")
    if isinstance(content, str) and content.strip():
        raw_lines = content.splitlines()
        lines.append(f"  content ({len(raw_lines)} lines, showing first {max_lines}):")
        for i, row in enumerate(raw_lines[:max_lines], start=1):
            lines.append(f"    {i:4d} | {row[:240]}")
        if len(raw_lines) > max_lines:
            lines.append(f"    … ({len(raw_lines) - max_lines} more lines)")
    return lines


def _fallback_summary_from_tools(messages: list[BaseMessage]) -> str:
    """Structured recap of successful retrieval tools when the model emits no final assistant text."""
    chunks: list[str] = []
    grep_remaining = 24
    for message in messages:
        if not isinstance(message, ToolMessage):
            continue
        name = getattr(message, "name", "")
        if name not in (
            "list_files",
            "get_imports",
            "grep_pattern",
            "parse_ast_calls",
            "read_file",
        ):
            continue
        payload = _tool_payload(message)
        if not isinstance(payload, dict) or payload.get("status") != "success":
            continue
        if name == "list_files":
            chunks.append("[list_files]")
            chunks.extend(_format_list_files_block(payload))
            chunks.append("")
        elif name == "get_imports":
            chunks.append("[get_imports]")
            chunks.extend(_format_get_imports_block(payload))
            chunks.append("")
        elif name == "grep_pattern" and grep_remaining > 0:
            chunks.append("[grep_pattern]")
            g_lines, shown = _format_grep_block(payload, grep_remaining)
            chunks.extend(g_lines)
            grep_remaining -= shown
            chunks.append("")
        elif name == "parse_ast_calls":
            chunks.append("[parse_ast_calls]")
            chunks.extend(_format_parse_ast_calls_block(payload))
            chunks.append("")
        elif name == "read_file":
            chunks.append("[read_file]")
            chunks.extend(_format_read_file_block(payload))
            chunks.append("")
    if not chunks:
        return (
            "No assistant final summary was generated and no successful "
            "list_files/get_imports/grep_pattern/parse_ast_calls/read_file "
            "tool payloads produced fallback prose. Use essential_tool_outputs "
            "in the Input JSON if present."
        )
    return (
        "Fallback (no assistant final summary).\n\n"
        "Collected retrieval tool traces:\n\n" + "\n".join(chunks).rstrip()
    )


def _collect_findings(messages: list[BaseMessage]) -> dict[str, Any]:
    """Collect formatter input: optional final assistant summary plus bounded tool payloads."""
    ai_texts: list[str] = []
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
            imports = payload.get("imports") or []
            capped = imports[:40] if isinstance(imports, list) else imports
            return {
                "status": payload.get("status"),
                "file_path": payload.get("file_path"),
                "packages": payload.get("packages", []),
                "imports": capped,
            }

        if tool_name == "list_files":
            return {
                "status": payload.get("status"),
                "directory": payload.get("directory"),
                "files_count": len(payload.get("files", [])),
                "directories_count": len(payload.get("directories", [])),
            }

        return payload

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

    essential_tool_outputs = essential_tool_outputs[-40:]
    final_summary = ai_texts[-1] if ai_texts else ""
    if not final_summary.strip():
        final_summary = _fallback_summary_from_tools(messages)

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
    baseline_payload = (
        json.dumps(state.baseline_test_report, indent=2, default=str)
        if state.baseline_test_report is not None
        else "null"
    )
    user_message = (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        "Baseline test run output (suite executed once before retrieval; mirrors "
        "validator semantics — same command and cwd):\n"
        f"{baseline_payload}\n\n"
        "Begin retrieval. Use the read-only tools to locate migration-relevant "
        "uses of packages that changed per the SBOM diff. Finish with one clear "
        "final assistant message that summarizes findings (files, snippets, APIs) "
        "for the downstream formatter; list concrete evidence from tools, do not invent."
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
