"""LangChain callbacks that mirror pipeline activity into ``logs/run_*.log``."""

from __future__ import annotations

import json
from time import perf_counter
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from utils.budget_tracker import BudgetTracker, LlmCallBudgetHandler
from utils.event_logger import _preview, write


def resolve_run_name(
    *,
    serialized: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    configurable: dict[str, Any] | None = None,
) -> str:
    """Derive a human-readable agent/run label for log lines."""
    md = metadata or {}
    for key in ("lc_agent_name", "langgraph_node", "run_name"):
        value = md.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    conf = configurable or {}
    if conf.get("ls_agent_type") == "subagent":
        agent_name = md.get("lc_agent_name")
        if isinstance(agent_name, str) and agent_name.strip():
            return agent_name.strip()
        return "subagent"

    if serialized:
        name = serialized.get("name")
        if isinstance(name, str) and name.strip() and name not in {"ChatOllama", "RunnableSequence"}:
            return name.strip()
        id_path = serialized.get("id")
        if isinstance(id_path, list) and id_path:
            tail = [str(part) for part in id_path[-3:] if part]
            if tail:
                return "/".join(tail)

    return "pipeline"


def _tool_name(serialized: dict[str, Any]) -> str:
    name = serialized.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    id_path = serialized.get("id")
    if isinstance(id_path, list) and id_path:
        return str(id_path[-1])
    return "unknown_tool"


def _format_tool_args(inputs: dict[str, Any] | None, input_str: str) -> str:
    if inputs:
        try:
            return json.dumps(inputs, ensure_ascii=False, default=str)
        except Exception:
            return str(inputs)
    return input_str


class PipelineEventCallbackHandler(BaseCallbackHandler):
    """Write LLM, tool, and handoff events to the pipeline log sink."""

    def __init__(self) -> None:
        self._llm_started: dict[UUID, float] = {}
        self._tool_names: dict[UUID, str] = {}

    def _log(self, run_name: str, event: str, detail: str = "") -> None:
        suffix = f"  {detail}" if detail else ""
        write(f"  [{run_name}] {event}{suffix}")

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        run_name = resolve_run_name(serialized=serialized, metadata=metadata)
        model = serialized.get("name", "chat_model")
        self._llm_started[run_id] = perf_counter()
        msg_batches = len(messages) if messages else 0
        self._log(run_name, f"LLM START model={model} message_batches={msg_batches}")

    def on_chat_model_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        started = self._llm_started.pop(run_id, None)
        elapsed = perf_counter() - started if started is not None else 0.0
        run_name = resolve_run_name(metadata=metadata)
        self._log(
            run_name,
            "LLM ERROR",
            f"elapsed={elapsed:.2f}s type={error.__class__.__name__} message={error}",
        )

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        started = self._llm_started.pop(run_id, None)
        elapsed = perf_counter() - started if started is not None else 0.0
        run_name = resolve_run_name(metadata=metadata)
        tokens = None
        if response.llm_output and isinstance(response.llm_output, dict):
            tokens = response.llm_output.get("token_usage") or response.llm_output.get("usage")
        token_preview = _preview(tokens) if tokens else "<none>"
        self._log(
            run_name,
            "LLM END",
            f"elapsed={elapsed:.2f}s tokens={token_preview}",
        )

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        tool_name = _tool_name(serialized)
        self._tool_names[run_id] = tool_name
        run_name = resolve_run_name(serialized=serialized, metadata=metadata)
        args_preview = _format_tool_args(inputs, input_str)
        self._log(run_name, f"TOOL CALL  {tool_name}({args_preview})")
        if tool_name == "task" and inputs:
            subagent_type = inputs.get("subagent_type")
            if subagent_type:
                self._log(run_name, f"HANDOFF subagent={subagent_type}")

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        tool_name = self._tool_names.pop(run_id, "unknown_tool")
        run_name = resolve_run_name(metadata=metadata)
        self._log(run_name, f"TOOL RESP  {tool_name}: {_preview(output)}")

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        tool_name = self._tool_names.pop(run_id, "unknown_tool")
        run_name = resolve_run_name(metadata=metadata)
        self._log(
            run_name,
            "TOOL ERROR",
            f"{tool_name} type={error.__class__.__name__} message={error}",
        )

    def on_chain_start(
        self,
        serialized: dict[str, Any],
        inputs: dict[str, Any],
        *,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        chain_name = _tool_name(serialized)
        if chain_name != "task":
            return
        run_name = resolve_run_name(serialized=serialized, metadata=metadata)
        subagent_type = None
        if isinstance(inputs, dict):
            subagent_type = inputs.get("subagent_type")
        if subagent_type:
            self._log(run_name, f"HANDOFF subagent={subagent_type}")


def build_pipeline_callbacks(
    *,
    budget_tracker: BudgetTracker | None = None,
) -> list[BaseCallbackHandler]:
    """Return callback handlers for a pipeline run (logging + optional budget)."""
    handlers: list[BaseCallbackHandler] = [PipelineEventCallbackHandler()]
    if budget_tracker is not None:
        handlers.append(LlmCallBudgetHandler(budget_tracker))
    return handlers
