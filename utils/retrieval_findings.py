"""Build `retriever_findings` (fallback prose + trimmed tool payloads for the manifest formatter).

Limits load from optional ``[retriever_findings]`` in ``pipeline.toml`` (repo root).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from utils.agent_utils import (
    message_text,
    parse_tool_content,
    tool_content_as_dict,
)

_PIPELINE_TOML = Path(__file__).resolve().parent.parent / "pipeline.toml"


RETRIEVAL_TOOL_NAMES = frozenset({
    "list_files",
    "get_imports",
    "grep_pattern",
    "parse_ast_calls",
    "read_file",
})


@dataclass(frozen=True)
class RetrieverFindingsLimits:
    """Caps for prose fallback rows and compact ``essential_tool_outputs``."""

    # Fallback prose (`final_summary` when the agent emits no usable text)
    snippet_max_chars: int = 240
    grep_fallback_match_budget: int = 24
    fallback_import_statement_rows: int = 50
    fallback_list_files_max_files: int = 48
    fallback_list_files_max_directories: int = 24
    fallback_parse_ast_max_sites: int = 16
    fallback_read_file_content_lines: int = 72

    # Compact payloads for manifest formatter (`essential_tool_outputs`)
    essential_tool_outputs_keep_last: int = 40
    trim_grep_max_matches: int = 8
    trim_parse_ast_max_call_sites: int = 8
    trim_get_imports_max_rows: int = 40


def merge_retriever_limits(overrides: Mapping[str, Any] | None) -> RetrieverFindingsLimits:
    """Apply unknown keys filtered out; coerce known fields to ``int``."""
    base = RetrieverFindingsLimits()
    if not overrides:
        return base
    valid = RetrieverFindingsLimits.__dataclass_fields__
    updates: dict[str, Any] = {}
    for key, raw in overrides.items():
        if key not in valid or raw is None:
            continue
        updates[key] = int(raw)
    return replace(base, **updates) if updates else base


def load_retriever_findings_limits() -> RetrieverFindingsLimits:
    if not _PIPELINE_TOML.is_file():
        return RetrieverFindingsLimits()
    with _PIPELINE_TOML.open("rb") as f:
        data = tomllib.load(f)
    section = data.get("retriever_findings")
    return merge_retriever_limits(section if isinstance(section, dict) else None)


@dataclass
class _GrepBudget:
    remaining: int


@dataclass(frozen=True)
class _RetrievalHandlers:
    trim: Callable[[dict[str, Any]], dict[str, Any]]
    fallback_lines: Callable[[dict[str, Any], _GrepBudget], list[str] | None]


def _lines_get_imports_block(payload: dict[str, Any], limits: RetrieverFindingsLimits) -> list[str]:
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
        max_rows = limits.fallback_import_statement_rows
        for row in imports[:max_rows]:
            if isinstance(row, dict) and isinstance(row.get("statement"), str):
                lines.append(f"    - {row['statement']}")
    return lines


def _lines_grep_block(
    payload: dict[str, Any],
    max_matches: int,
    limits: RetrieverFindingsLimits,
) -> tuple[list[str], int]:
    lines: list[str] = []
    matches = payload.get("matches") or []
    total = payload.get("total_matches")
    if not isinstance(matches, list):
        return lines, 0
    lines.append(f"  total_matches: {total if isinstance(total, int) else len(matches)}")
    shown = 0
    snippet = limits.snippet_max_chars
    for m in matches:
        if shown >= max_matches:
            break
        if not isinstance(m, dict):
            continue
        relpath = m.get("file_path", "?")
        line_no = int(m.get("line_number", 0))
        content_lines = str(m.get("line_content", "")).strip().replace("\n", " ")
        lines.append(f"    - {relpath}:{line_no} | {content_lines[:snippet]}")
        shown += 1
    return lines, shown


def _lines_list_files_block(payload: dict[str, Any], limits: RetrieverFindingsLimits) -> list[str]:
    lines: list[str] = []
    if payload.get("directory"):
        lines.append(f"  directory: {payload['directory']}")
    files = payload.get("files") or []
    dirs = payload.get("directories") or []
    max_files = limits.fallback_list_files_max_files
    max_dirs = limits.fallback_list_files_max_directories
    if isinstance(files, list):
        lines.append(f"  files ({len(files)}):")
        for f in files[:max_files]:
            lines.append(f"    - {f}")
        if len(files) > max_files:
            lines.append(f"    … ({len(files) - max_files} more)")
    if isinstance(dirs, list) and dirs:
        lines.append(f"  directories ({len(dirs)}):")
        for d in dirs[:max_dirs]:
            lines.append(f"    - {d}")
    return lines


def _lines_parse_ast_calls_block(payload: dict[str, Any], limits: RetrieverFindingsLimits) -> list[str]:
    lines: list[str] = []
    fp = payload.get("file_path")
    if fp:
        lines.append(f"  file_path: {fp}")
    sites = payload.get("call_sites") or []
    total = payload.get("total")
    snippet = limits.snippet_max_chars
    max_sites = limits.fallback_parse_ast_max_sites
    if isinstance(total, int):
        lines.append(f"  total: {total}")
    if isinstance(sites, list):
        lines.append("  call_sites:")
        for site in sites[:max_sites]:
            if not isinstance(site, dict):
                continue
            ln = site.get("line", "?")
            expr = str(site.get("expression", "")).strip().replace("\n", " ")
            lines.append(f"    - line {ln}: {expr[:snippet]}")
    return lines


def _lines_read_file_block(payload: dict[str, Any], limits: RetrieverFindingsLimits) -> list[str]:
    lines: list[str] = []
    fp = payload.get("file_path")
    if fp:
        lines.append(f"  file_path: {fp}")
    rl = payload.get("returned_lines")
    if rl is not None:
        lines.append(f"  returned_lines: {rl}")
    content = payload.get("content")
    max_lines = limits.fallback_read_file_content_lines
    snippet = limits.snippet_max_chars
    if isinstance(content, str) and content.strip():
        raw_lines = content.splitlines()
        lines.append(f"  content ({len(raw_lines)} lines, showing first {max_lines}):")
        for i, row in enumerate(raw_lines[:max_lines], start=1):
            lines.append(f"    {i:4d} | {row[:snippet]}")
        if len(raw_lines) > max_lines:
            lines.append(f"    … ({len(raw_lines) - max_lines} more lines)")
    return lines


def _trim_list_files(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": payload.get("status"),
        "directory": payload.get("directory"),
        "files_count": len(payload.get("files", [])),
        "directories_count": len(payload.get("directories", [])),
    }


def _build_registry(limits: RetrieverFindingsLimits) -> dict[str, _RetrievalHandlers]:
    def trim_grep(payload: dict[str, Any]) -> dict[str, Any]:
        matches = payload.get("matches") or []
        n = limits.trim_grep_max_matches
        return {
            "status": payload.get("status"),
            "total_matches": payload.get("total_matches", len(matches)),
            "matches": matches[:n],
        }

    def trim_parse_ast(payload: dict[str, Any]) -> dict[str, Any]:
        call_sites = payload.get("call_sites") or []
        n = limits.trim_parse_ast_max_call_sites
        return {
            "status": payload.get("status"),
            "file_path": payload.get("file_path"),
            "total": payload.get("total", len(call_sites)),
            "call_sites": call_sites[:n],
        }

    def trim_read_file(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": payload.get("status"),
            "file_path": payload.get("file_path"),
            "returned_lines": payload.get("returned_lines"),
            "content": payload.get("content"),
        }

    def trim_get_imports(payload: dict[str, Any]) -> dict[str, Any]:
        imports = payload.get("imports") or []
        n = limits.trim_get_imports_max_rows
        capped = imports[:n] if isinstance(imports, list) else imports
        return {
            "status": payload.get("status"),
            "file_path": payload.get("file_path"),
            "packages": payload.get("packages", []),
            "imports": capped,
        }

    def fallback_list_files(payload: dict[str, Any], _g: _GrepBudget) -> list[str]:
        return _lines_list_files_block(payload, limits)

    def fallback_get_imports(payload: dict[str, Any], _g: _GrepBudget) -> list[str]:
        return _lines_get_imports_block(payload, limits)

    def fallback_grep(payload: dict[str, Any], g: _GrepBudget) -> list[str] | None:
        if g.remaining <= 0:
            return None
        body, shown = _lines_grep_block(payload, g.remaining, limits)
        g.remaining -= shown
        return body

    def fallback_parse_ast(payload: dict[str, Any], _g: _GrepBudget) -> list[str]:
        return _lines_parse_ast_calls_block(payload, limits)

    def fallback_read_file(payload: dict[str, Any], _g: _GrepBudget) -> list[str]:
        return _lines_read_file_block(payload, limits)

    return {
        "list_files": _RetrievalHandlers(_trim_list_files, fallback_list_files),
        "get_imports": _RetrievalHandlers(trim_get_imports, fallback_get_imports),
        "grep_pattern": _RetrievalHandlers(trim_grep, fallback_grep),
        "parse_ast_calls": _RetrievalHandlers(trim_parse_ast, fallback_parse_ast),
        "read_file": _RetrievalHandlers(trim_read_file, fallback_read_file),
    }


def trim_for_formatter(
    tool_name: str,
    payload: Any,
    registry: dict[str, _RetrievalHandlers],
) -> Any:
    spec = registry.get(tool_name)
    if spec is None or not isinstance(payload, dict):
        return payload
    return spec.trim(payload)


def fallback_summary_from_tools(
    messages: list[BaseMessage],
    registry: dict[str, _RetrievalHandlers],
    limits: RetrieverFindingsLimits,
) -> str:
    chunks: list[str] = []
    budget = _GrepBudget(limits.grep_fallback_match_budget)
    for message in messages:
        if not isinstance(message, ToolMessage):
            continue
        tool_name = getattr(message, "name", "")
        spec = registry.get(tool_name)
        if spec is None:
            continue
        payload = tool_content_as_dict(message)
        if not isinstance(payload, dict) or payload.get("status") != "success":
            continue
        body = spec.fallback_lines(payload, budget)
        if body is None:
            continue
        chunks.append(f"[{tool_name}]")
        chunks.extend(body)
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


def collect_retriever_findings(
    messages: list[BaseMessage],
    *,
    limits: RetrieverFindingsLimits | None = None,
) -> dict[str, Any]:
    limits = limits or load_retriever_findings_limits()
    registry = _build_registry(limits)
    ai_texts: list[str] = []
    essential_tool_outputs: list[dict[str, Any]] = []

    for message in messages:
        if isinstance(message, AIMessage):
            text = message_text(message).strip()
            if text:
                ai_texts.append(text)
        if isinstance(message, ToolMessage):
            tool_name = getattr(message, "name", "")
            if tool_name not in RETRIEVAL_TOOL_NAMES:
                continue
            payload = tool_content_as_dict(message)
            if payload is None:
                payload = parse_tool_content(getattr(message, "content", None))
            trimmed = trim_for_formatter(tool_name, payload, registry)
            essential_tool_outputs.append({"name": tool_name, "content": trimmed})

    tail = limits.essential_tool_outputs_keep_last
    essential_tool_outputs = essential_tool_outputs[-tail:] if tail > 0 else essential_tool_outputs

    final_summary = ai_texts[-1] if ai_texts else ""
    if not final_summary.strip():
        final_summary = fallback_summary_from_tools(messages, registry, limits)

    return {
        "final_summary": final_summary,
        "essential_tool_outputs": essential_tool_outputs,
    }
