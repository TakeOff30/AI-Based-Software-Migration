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
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from langchain.agents.structured_output import StructuredOutputError
from langgraph.errors import GraphRecursionError

from utils.budget_tracker import load_llm_timeout_seconds
from utils.llm_config import LlmSettings, load_llm_settings

#: Sampling temperature for every pipeline agent; 0 keeps benchmark runs reproducible.
AGENT_TEMPERATURE = 0.0

#: Generated-token cap per agent turn (orchestrator, fixer, patch reviewer, web search).
#: Reasoning counts against it. Uncapped, every agent looped for 131,072 tokens in one turn
#: at least once (7-9 minutes); legitimate turns peaked at 24.8k, so the cap only stops loops.
DEFAULT_SUBAGENT_NUM_PREDICT = 32768

logger = logging.getLogger(__name__)


@dataclass
class AgentRun:
    """Last ``stream_mode="values"`` snapshot of an agent run and whether it was cut short."""

    state: dict[str, Any] = field(default_factory=dict)
    recursion_limit_hit: bool = False
    #: Raised by provider-native structured output when the final reply does not parse.
    structured_output_error: StructuredOutputError | None = None
    #: The provider could not parse a tool call of the model's last reply (kept only on request).
    tool_call_error: Exception | None = None


def stream_agent_to_completion(
    agent: Any,
    inputs: dict[str, Any],
    config: dict[str, Any],
    *,
    agent_name: str,
    keep_tool_call_errors: bool = False,
) -> AgentRun:
    """Stream the agent's cumulative state so a recursion-limit stop or an unparseable final
    reply keeps the work done so far.

    With ``keep_tool_call_errors`` a provider error on a malformed tool call also ends the run
    with the snapshot instead of raising (callers that retry the whole run leave it off).
    """
    run = AgentRun()
    try:
        for state in agent.stream(inputs, config, stream_mode="values"):
            if isinstance(state, dict):
                run.state = state
    except GraphRecursionError as exc:
        run.recursion_limit_hit = True
        logger.warning(
            "%s hit its recursion limit; keeping %d message(s): %s",
            agent_name,
            len(run.state.get("messages") or []),
            exc,
        )
    except StructuredOutputError as exc:
        run.structured_output_error = exc
        logger.warning(
            "%s gave a final reply that does not parse; keeping %d message(s): %s Reply starts: %r",
            agent_name,
            len(run.state.get("messages") or []),
            exc,
            exc.ai_message.text[:300] if getattr(exc, "ai_message", None) else "",
        )
    except Exception as exc:
        if not (keep_tool_call_errors and is_recoverable_llm_tool_call_error(exc)):
            raise
        run.tool_call_error = exc
        logger.warning(
            "%s: the provider could not parse a tool call; keeping %d message(s): %s",
            agent_name,
            len(run.state.get("messages") or []),
            sanitize_llm_error_for_repair(exc),
        )
    return run


def close_dangling_tool_calls(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Answer the tool calls of a trailing AI turn that the stop left unexecuted.

    OpenAI-compatible endpoints reject a conversation in which a tool call has no result.
    """
    if not messages or not isinstance(messages[-1], AIMessage):
        return list(messages)
    closing = [
        ToolMessage(content="Not executed: the tool budget was exhausted.", tool_call_id=call["id"])
        for call in messages[-1].tool_calls
    ]
    return [*messages, *closing]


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


def make_chat_model(
    *,
    temperature: float,
    num_predict: int | None = None,
) -> BaseChatModel:
    """Build a chat model from ``LLM_PROVIDER`` (ollama, vllm, openrouter, or gemini)."""
    settings = load_llm_settings()
    if settings.provider == "ollama":
        return _build_chat_ollama(settings, temperature=temperature, num_predict=num_predict)
    if settings.provider == "openrouter":
        return _build_chat_openrouter(settings, temperature=temperature, num_predict=num_predict)
    if settings.provider == "gemini":
        return _build_chat_gemini(settings, temperature=temperature, num_predict=num_predict)
    return _build_chat_openai(settings, temperature=temperature, num_predict=num_predict)


def make_chat_ollama(
    *,
    temperature: float,
    num_predict: int | None = None,
) -> BaseChatModel:
    """Deprecated alias for :func:`make_chat_model`."""
    return make_chat_model(temperature=temperature, num_predict=num_predict)


class ToolNamingChatOllama(ChatOllama):
    """ChatOllama that names the function behind each tool result.

    langchain-ollama sends a tool result with only its `tool_call_id`, and Ollama's /api/chat
    does not map the id back to a name, so gpt-oss's template renders every result as coming
    from `functions.` (no name). Ollama's OpenAI-compatible endpoint, which the TimeMachine-Bench
    baseline uses, does recover it.
    """

    def _convert_messages_to_ollama_messages(self, messages: list[BaseMessage]) -> list:
        converted = list(super()._convert_messages_to_ollama_messages(messages))
        called = {
            call["id"]: call["name"]
            for message in messages
            if isinstance(message, AIMessage)
            for call in message.tool_calls
        }
        # The conversion is one Ollama message per input message, in order.
        for message, ollama_message in zip(messages, converted, strict=True):
            if isinstance(message, ToolMessage):
                ollama_message["tool_name"] = message.name or called.get(message.tool_call_id, "")
        return converted


def _build_chat_ollama(
    settings: LlmSettings,
    *,
    temperature: float,
    num_predict: int | None,
) -> ToolNamingChatOllama:
    kwargs: dict[str, Any] = {
        "model": settings.model,
        "temperature": temperature,
        "base_url": settings.base_url,
        "num_ctx": int(os.getenv("OLLAMA_NUM_CTX", "8192")),
    }
    if num_predict is not None:
        kwargs["num_predict"] = num_predict
    kwargs["client_kwargs"] = {"timeout": settings.timeout_seconds}
    if ollama_disable_streaming_for_agents():
        kwargs["disable_streaming"] = True
    reasoning = llm_reasoning()
    if reasoning is not None:
        kwargs["reasoning"] = reasoning
    return ToolNamingChatOllama(**kwargs)


def _build_chat_openrouter(
    settings: LlmSettings,
    *,
    temperature: float,
    num_predict: int | None,
) -> BaseChatModel:
    """OpenRouter through its own LangChain client.

    `ChatOpenAI` drops OpenRouter's `reasoning` / `reasoning_details` response fields, so a
    reasoning model lost its reasoning between calls; `ChatOpenRouter` keeps them in
    `additional_kwargs` and sends them back.
    """
    from langchain_openrouter import ChatOpenRouter

    kwargs: dict[str, Any] = {
        "model": settings.model,
        "temperature": temperature,
        "base_url": settings.base_url,
        "api_key": settings.api_key,
        "timeout": int(settings.timeout_seconds * 1000),
        "reasoning": openrouter_reasoning(llm_reasoning()),
    }
    if num_predict is not None:
        kwargs["max_tokens"] = num_predict
    if settings.provider_routing is not None:
        kwargs["openrouter_provider"] = settings.provider_routing
    return ChatOpenRouter(**kwargs)


def _build_chat_openai(
    settings: LlmSettings,
    *,
    temperature: float,
    num_predict: int | None,
) -> ChatOpenAI:
    kwargs: dict[str, Any] = {
        "model": settings.model,
        "temperature": temperature,
        "base_url": settings.base_url,
        "api_key": settings.api_key or "EMPTY",
        "timeout": settings.timeout_seconds,
    }
    if num_predict is not None:
        kwargs["max_tokens"] = num_predict
    if settings.provider_routing is not None:
        kwargs["extra_body"] = {"provider": settings.provider_routing}
    return ChatOpenAI(**kwargs)


def _build_chat_gemini(
    settings: LlmSettings,
    *,
    temperature: float,
    num_predict: int | None,
) -> ChatGoogleGenerativeAI:
    # Gemini 3 rejects a turn whose earlier tool calls come back without their thought
    # signatures; its OpenAI-compatible endpoint drops them, the native client keeps them.
    return ChatGoogleGenerativeAI(
        model=settings.model,
        temperature=temperature,
        google_api_key=settings.api_key,
        max_output_tokens=num_predict,
        timeout=settings.timeout_seconds,
    )


def llm_timeout_seconds() -> float:
    """Effective LLM request timeout (``LLM_TIMEOUT``, ``OLLAMA_LLM_TIMEOUT``, or pipeline.toml)."""
    timeout_raw = (
        os.getenv("LLM_TIMEOUT", "").strip()
        or os.getenv("OLLAMA_LLM_TIMEOUT", "").strip()
    )
    return float(timeout_raw) if timeout_raw else load_llm_timeout_seconds()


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


def llm_reasoning() -> bool | str | None:
    """``LLM_REASONING``: whether a reasoning model's reasoning is kept, for every provider.

    Unset keeps the provider's default. ``true`` (or a level: ``low``, ``medium``, ``high``)
    keeps the reasoning as ``reasoning_content`` and sends it back with the message on the
    next call. Left unset, a thinking model still reasons but the client drops it, so every
    call of an agent loop starts without its earlier reasoning.
    """
    raw = os.getenv("LLM_REASONING", "").strip().lower()
    if not raw:
        return None
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return raw


def openrouter_reasoning(setting: bool | str | None) -> dict[str, Any] | None:
    """The ``reasoning`` request parameter of OpenRouter for an ``LLM_REASONING`` setting."""
    if setting is None:
        return None
    if isinstance(setting, bool):
        return {"enabled": setting}
    return {"effort": setting}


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


_T = TypeVar("_T")

#: Provider-side noise worth one more try; anything else is a real fault.
_TRANSIENT_PROVIDER_MARKERS = (
    "Provider returned error",       # upstream 400 relayed by OpenRouter
    "A Timeout Occurred",            # OpenRouter 504 gateway timeout
    "'code': 504",
    "'code': 502",
    "Internal Server Error",         # Ollama cloud error sent inside the stream (status -1)
)
_RETRY_BACKOFF_SECONDS = (5, 20)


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
            time.sleep(_RETRY_BACKOFF_SECONDS[min(attempt - 1, len(_RETRY_BACKOFF_SECONDS) - 1)])
    raise AssertionError("unreachable")
