"""Utilities for LangGraph/LangChain agents and pipeline tools.

Includes tool decorators, LangChain message parsing,
best-effort JSON extraction from noisy LLM output, and migration-plan numbering.
"""

from __future__ import annotations

import ast
import functools
import inspect
import json
import os
import re
import time
from typing import Any, Callable, TypeVar

from langchain_core.messages import BaseMessage, ToolMessage

from models import ValidationReport


def tool_guard(func):
    """
    Decorator for all tool functions. Catches any unhandled exception and
    returns a structured error dict instead of propagating into the LangGraph
    agent run, which would abort the whole pipeline.

    Also coerces common LLM type mistakes at the boundary:
    - int parameters passed as strings (e.g. start_line="62" -> 62)
    - bool parameters passed as strings (e.g. recursive="true" -> True)
    """
    sig = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        for param_name, value in bound.arguments.items():
            annotation = sig.parameters[param_name].annotation
            if annotation is inspect.Parameter.empty or value is None:
                continue
            origin = getattr(annotation, "__origin__", annotation)
            if origin is int and isinstance(value, str):
                try:
                    bound.arguments[param_name] = int(value)
                except ValueError:
                    pass
            elif origin is bool and isinstance(value, str):
                bound.arguments[param_name] = value.lower() not in ("false", "0", "no", "")

        try:
            return func(*bound.args, **bound.kwargs)
        except Exception as e:
            return {
                "status": "error",
                "tool": func.__name__,
                "exception": type(e).__name__,
                "message": str(e),
            }

    return wrapper


def message_text(message: BaseMessage) -> str:
    """Plain text of a message whose content may be a string or a list of parts."""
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


def parse_tool_content(raw: Any) -> Any:
    """Decode JSON strings, then try Python literal dicts (e.g. LangChain ``repr`` payloads)."""
    if isinstance(raw, str):
        s = raw.strip()
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
        if len(s) >= 2 and s[0] == "{":
            try:
                parsed = ast.literal_eval(s)
            except (ValueError, SyntaxError):
                return raw
            return parsed
        return raw
    return raw


def serialize_tool_message(message: ToolMessage) -> dict[str, Any]:
    """Tool name plus parsed ``content`` (dict/list from JSON, else str)."""
    content = message.content
    if isinstance(content, (dict, list)):
        return {"name": message.name, "content": content}
    if isinstance(content, str):
        parsed = parse_tool_content(content)
        return {"name": message.name, "content": parsed}
    return {"name": message.name, "content": str(content)}


def tool_content_as_dict(message: ToolMessage) -> dict[str, Any] | None:
    raw = message.content
    if isinstance(raw, dict):
        return raw
    parsed = parse_tool_content(raw)
    return parsed if isinstance(parsed, dict) else None


def extract_last_valid_json(text: str) -> dict[str, Any] | None:
    """Best-effort JSON recovery from mixed model output."""
    if not text:
        return None

    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if not cleaned:
        cleaned = text.strip()

    fence_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    candidates = re.findall(r"\{[\s\S]*?\}", cleaned)
    for candidate in reversed(candidates):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def migration_plan_iteration(validation_report: ValidationReport | None) -> int:
    """Logical migration attempt count for the next MigrationPlan.

    First plan (before any ValidationReport): 1.

    After validation, the emitted report carries ``iteration`` 0 on the first
    validation pass; the following migration cycle is attempt 2 — hence ``+ 2``.
    """
    if validation_report is None:
        return 1
    return int(validation_report.iteration) + 2


_T = TypeVar("_T")

#: OpenRouter relays an upstream rejection as HTTP 400 with this message; the same
#: request succeeds on the next attempt, so it is a transient fault, not a bad request.
_TRANSIENT_PROVIDER_MARKERS = (
    "Provider returned error",       # upstream 400 relayed by OpenRouter
    "A Timeout Occurred",            # OpenRouter 504 gateway timeout
    "'code': 504",
    "'code': 502",
)
_RETRY_BACKOFF_SECONDS = (3.0, 10.0)


def is_transient_provider_error(exc: BaseException) -> bool:
    text = str(exc)
    return any(marker in text for marker in _TRANSIENT_PROVIDER_MARKERS)


def invoke_with_provider_retry(invoke: Callable[[], _T], *, attempts: int = 3) -> _T:
    """Call ``invoke`` up to ``attempts`` times, retrying only transient provider rejections."""
    for attempt in range(1, attempts + 1):
        try:
            return invoke()
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt == attempts or not is_transient_provider_error(exc):
                raise
            delay = _RETRY_BACKOFF_SECONDS[min(attempt - 1, len(_RETRY_BACKOFF_SECONDS) - 1)]
            time.sleep(delay)
    raise AssertionError("unreachable")
