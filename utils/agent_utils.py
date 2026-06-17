"""Utilities for LangGraph/LangChain agents and pipeline tools.

Includes tool decorators, chat model factory (Ollama / OpenAI-compatible),
LangChain message parsing, best-effort JSON extraction from noisy LLM output.
"""

from __future__ import annotations

import ast
import functools
import inspect
import json
import os
import re
from typing import Any, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from utils.budget_tracker import load_llm_timeout_seconds
from utils.llm_config import LlmSettings, load_llm_settings

OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

T = TypeVar("T", bound=BaseModel)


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


def llm_provider() -> str:
    """Active LLM backend: ``ollama`` (default), ``openrouter``, or ``vllm``."""
    return os.getenv("LLM_PROVIDER", "ollama").strip().lower()


def uses_openai_compatible_structured_output() -> bool:
    """Whether structured subagents should avoid provider-native JSON binding."""
    return llm_provider() in ("openrouter", "vllm", "openai")


def structured_response_format(schema: type[T]) -> type[T] | Any:
    """Return ToolStrategy for OpenAI-compatible APIs; raw schema for Ollama (AutoStrategy)."""
    if uses_openai_compatible_structured_output():
        from langchain.agents.structured_output import ToolStrategy

        return ToolStrategy(schema=schema)
    return schema


def _llm_timeout_seconds() -> float:
    timeout_raw = os.getenv("OLLAMA_LLM_TIMEOUT", "").strip()
    return float(timeout_raw) if timeout_raw else load_llm_timeout_seconds()


def _make_openai_compatible_chat(
    *,
    temperature: float,
    num_predict: int | None,
    timeout_seconds: float,
) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph LLM nodes")

    provider = llm_provider()
    if provider == "openrouter":
        base_url = os.getenv("OPENROUTER_API_BASE", OPENROUTER_DEFAULT_BASE_URL).strip()
        api_key = os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ValueError("OPENROUTER_API_KEY (or OPENAI_API_KEY) is required when LLM_PROVIDER=openrouter")
    else:
        base_url = os.getenv("OPENAI_API_BASE", "http://localhost:8000/v1").strip()
        api_key = os.getenv("OPENAI_API_KEY", "EMPTY")

    kwargs: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "base_url": base_url,
        "api_key": api_key,
        "timeout": timeout_seconds,
    }
    if num_predict is not None:
        kwargs["max_tokens"] = num_predict
    return ChatOpenAI(**kwargs)


def make_chat_ollama(
    *,
    temperature: float,
    num_predict: int | None = None,
) -> BaseChatModel:
    """Build the pipeline chat model (Ollama by default, or OpenAI-compatible APIs)."""
    provider = llm_provider()
    timeout_seconds = _llm_timeout_seconds()

    if provider in ("openrouter", "vllm", "openai"):
        return _make_openai_compatible_chat(
            temperature=temperature,
            num_predict=num_predict,
            timeout_seconds=timeout_seconds,
        )

    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required for LangGraph/Ollama nodes")


def _build_chat_ollama(
    settings: LlmSettings,
    *,
    temperature: float,
    num_predict: int | None,
) -> ChatOllama:
    kwargs: dict[str, Any] = {
        "model": settings.model,
        "temperature": temperature,
        "base_url": settings.base_url,
        "num_ctx": int(os.getenv("OLLAMA_NUM_CTX", "8192")),
    }
    if num_predict is not None:
        kwargs["num_predict"] = num_predict

    kwargs["client_kwargs"] = {"timeout": timeout_seconds}

    if ollama_disable_streaming_for_agents():
        kwargs["disable_streaming"] = True
    return ChatOllama(**kwargs)


def ollama_llm_timeout_seconds() -> float:
    """Effective LLM request timeout (``OLLAMA_LLM_TIMEOUT`` or pipeline.toml)."""
    return _llm_timeout_seconds()


def ollama_llm_timeout_seconds() -> float:
    """Deprecated alias for :func:`llm_timeout_seconds`."""
    return llm_timeout_seconds()


def is_timeout_like_elapsed(
    elapsed_seconds: float,
    timeout_seconds: float,
    *,
    ratio: float = 0.9,
) -> bool:
    """True when elapsed time is near the configured LLM timeout (streaming truncation signal)."""
    if timeout_seconds <= 0:
        return False
    return elapsed_seconds >= timeout_seconds * ratio


def ollama_disable_streaming_for_agents() -> bool:
    """Whether agent ChatOllama clients should use non-streaming mode."""
    raw = os.getenv("OLLAMA_DISABLE_STREAMING_FOR_AGENTS", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


_NON_RECOVERABLE_LLM_ERROR_MARKERS = (
    "model requires more system memory",
    "connection refused",
    "connection error",
    "rate limit",
    "quota exceeded",
    "authentication",
    "unauthorized",
    "forbidden",
    "not found",
)

_RECOVERABLE_LLM_TOOL_CALL_MARKERS = (
    "error parsing tool call",
    "no data received from ollama stream",
    "failed to parse tool call",
    "invalid tool call",
)


def _exception_message(exc: BaseException) -> str:
    return str(exc).strip()


def is_recoverable_llm_tool_call_error(exc: BaseException) -> bool:
    """True when the provider rejected malformed tool-call JSON (or empty stream) and a retry may help."""
    message = _exception_message(exc).lower()
    if not message:
        return False
    for marker in _NON_RECOVERABLE_LLM_ERROR_MARKERS:
        if marker in message:
            return False
    for marker in _RECOVERABLE_LLM_TOOL_CALL_MARKERS:
        if marker in message:
            return True
    return False


def sanitize_llm_error_for_repair(exc: BaseException, *, max_chars: int = 800) -> str:
    """Short error summary for orchestrator repair prompts (avoids huge raw tool-call dumps)."""
    text = _exception_message(exc)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


def tool_call_repair_human_message(exc: BaseException) -> HumanMessage:
    """Prompt the orchestrator to retry with a single valid tool call after provider parse failure."""
    summary = sanitize_llm_error_for_repair(exc)
    return HumanMessage(
        content=(
            "Your previous tool call was rejected by the LLM provider before it could run.\n"
            f"Provider error:\n{summary}\n\n"
            "Retry now with exactly ONE tool call. Requirements:\n"
            "- Use a supported run_* or deterministic tool name only.\n"
            "- Arguments must be valid JSON (no prose, markdown, or nested JSON inside strings).\n"
            "- For subagent handoffs, pass orchestrator_instructions as a plain string value "
            "(not a second JSON object or tool-call snippet).\n"
            "- Do not echo raw tool-call syntax or duplicate keys like orchestrator_ininstructions."
        )
    )


def message_text(message: BaseMessage) -> str:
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


def extract_first_json_object(text: str) -> dict[str, Any] | None:
    """Parse the first top-level JSON object, ignoring trailing prose or extra objects."""
    if not text:
        return None
    cleaned = text.strip()
    start = cleaned.find("{")
    if start < 0:
        return None
    try:
        parsed, _end = json.JSONDecoder().raw_decode(cleaned[start:])
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return extract_last_valid_json(cleaned)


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
