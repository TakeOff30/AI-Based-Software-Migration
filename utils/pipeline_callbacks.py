"""LangChain callbacks that mirror pipeline activity into ``logs/run_*.log``."""

from __future__ import annotations

import json
from time import perf_counter
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.callbacks.manager import dispatch_custom_event
from langchain_core.outputs import LLMResult
from langchain_core.runnables.config import var_child_runnable_config

from models import Blackboard
from utils.budget_tracker import BudgetTracker, LlmCallBudgetHandler
from utils.event_logger import _preview, write
from utils.token_usage import TokenUsageHandler

if TYPE_CHECKING:
    from models.testing import TestRunSnapshot

#: Custom callback event with the output of a test run on the migrated tree. The agents get
#: a short tail; an evaluation that wants the whole output listens for this event.
TEST_RUN_EVENT = "migration_test_run"


_GENERIC_RUN_NAMES = frozenset(
    {
        "ChatOllama",
        "RunnableSequence",
        "RunnableLambda",
        "tools",
        "agent",
    }
)

#: Tools that hand off to a subagent. `run_code_reviewer` is absent on purpose:
#: the CodeQL scan is not an agent and logs its own invocation.
_DELEGATE_TOOL_HANDOFFS = {
    "run_web_search": "web-search-agent",
    "run_fixer": "fixer-agent",
    "run_patch_reviewer": "patch-reviewer-agent",
}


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
        if isinstance(name, str) and name.strip() and name not in _GENERIC_RUN_NAMES:
            return name.strip()
        id_path = serialized.get("id")
        if isinstance(id_path, list) and id_path:
            tail = [str(part) for part in id_path[-3:] if part]
            if tail:
                return "/".join(tail)

    return "pipeline"


def _tool_name(serialized: dict[str, Any] | None) -> str:
    if not isinstance(serialized, dict):
        return "unknown_tool"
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


def _reply_shape(response: LLMResult) -> str:
    """Why a reply ended and what it carried: a reply cut at the token cap can come back empty."""
    generations = [g for batch in response.generations for g in batch]
    message = getattr(generations[0], "message", None) if generations else None
    if message is None:
        return "finish=<none>"
    metadata = message.response_metadata or {}
    finish = metadata.get("finish_reason") or metadata.get("done_reason") or "<none>"
    tool_calls = getattr(message, "tool_calls", [])
    shape = (
        f"finish={finish} content_chars={len(message.text)} "
        f"tool_calls={len(tool_calls)} "
        f"invalid_tool_calls={len(getattr(message, 'invalid_tool_calls', []))}"
    )
    if tool_calls:
        shape += f" called=[{', '.join(call['name'] for call in tool_calls)}]"
    return shape


class PipelineEventCallbackHandler(BaseCallbackHandler):
    """Write LLM, tool, and handoff events to the pipeline log sink."""

    def __init__(self) -> None:
        self._llm_started: dict[UUID, float] = {}
        self._tool_names: dict[UUID, str] = {}
        self._run_labels: dict[UUID, str] = {}
        self._llm_run_labels: dict[UUID, str] = {}
        self._handoffs: dict[UUID, tuple[str, str, str]] = {}

    def _log(self, run_name: str, event: str, detail: str = "") -> None:
        suffix = f"  {detail}" if detail else ""
        write(f"  [{run_name}] {event}{suffix}")

    def _log_handoff_start(self, parent: str, subagent: str, tool_name: str) -> None:
        write(
            f"\n  [{parent}] ── HANDOFF START ──► {subagent}  (via {tool_name})"
        )

    def _log_handoff_end(self, parent: str, subagent: str, tool_name: str, output: Any) -> None:
        write(
            f"  [{parent}] ◄── HANDOFF END ──── {subagent}  "
            f"(via {tool_name})  result={_preview(output)}"
        )
        write("")

    def on_chat_model_start(
        self,
        serialized: dict[str, Any] | None,
        messages: list[list[Any]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        if not isinstance(serialized, dict):
            return
        run_name = resolve_run_name(serialized=serialized, metadata=metadata)
        model = serialized.get("name", "chat_model")
        self._llm_run_labels[run_id] = run_name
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
        run_name = self._llm_run_labels.pop(
            run_id,
            resolve_run_name(metadata=metadata),
        )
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
        run_name = self._llm_run_labels.pop(
            run_id,
            resolve_run_name(metadata=metadata),
        )
        tokens = None
        if response.llm_output and isinstance(response.llm_output, dict):
            tokens = response.llm_output.get("token_usage") or response.llm_output.get("usage")
        if not tokens:
            # Clients that leave `llm_output` empty (the Gemini client) report usage on the message.
            generations = [g for batch in response.generations for g in batch]
            message = getattr(generations[0], "message", None) if generations else None
            tokens = getattr(message, "usage_metadata", None)
        token_preview = _preview(tokens) if tokens else "<none>"
        self._log(
            run_name,
            "LLM END",
            f"elapsed={elapsed:.2f}s tokens={token_preview} {_reply_shape(response)}",
        )

    def on_tool_start(
        self,
        serialized: dict[str, Any] | None,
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
        self._run_labels[run_id] = run_name
        args_preview = _format_tool_args(inputs, input_str)
        self._log(run_name, f"TOOL CALL  {tool_name}({args_preview})")
        if tool_name == "task" and inputs:
            subagent_type = inputs.get("subagent_type")
            if subagent_type:
                self._handoffs[run_id] = (run_name, str(subagent_type), tool_name)
                self._log_handoff_start(run_name, str(subagent_type), tool_name)
        elif tool_name in _DELEGATE_TOOL_HANDOFFS:
            subagent = _DELEGATE_TOOL_HANDOFFS[tool_name]
            self._handoffs[run_id] = (run_name, subagent, tool_name)
            self._log_handoff_start(run_name, subagent, tool_name)

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        tool_name = self._tool_names.pop(run_id, "unknown_tool")
        handoff = self._handoffs.pop(run_id, None)
        run_name = self._run_labels.pop(
            run_id,
            resolve_run_name(metadata=metadata),
        )
        if handoff:
            parent, subagent, delegate_tool = handoff
            self._log_handoff_end(parent, subagent, delegate_tool, output)
        else:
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
        self._run_labels.pop(run_id, None)
        self._handoffs.pop(run_id, None)
        run_name = resolve_run_name(metadata=metadata)
        self._log(
            run_name,
            "TOOL ERROR",
            f"{tool_name} type={error.__class__.__name__} message={error}",
        )

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any] | None,
        *,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        return


def build_pipeline_callbacks(
    *,
    budget_tracker: BudgetTracker | None = None,
    board: Blackboard | None = None,
) -> list[BaseCallbackHandler]:
    """Return callback handlers for a pipeline run (logging + optional budget and token usage)."""
    handlers: list[BaseCallbackHandler] = [PipelineEventCallbackHandler()]
    if budget_tracker is not None:
        handlers.append(LlmCallBudgetHandler(budget_tracker))
    if board is not None:
        handlers.append(TokenUsageHandler(board))
    return handlers


def emit_test_run(snapshot: TestRunSnapshot, raw_output: str) -> None:
    """Report a test run, with its whole output, to the callbacks of the current run; outside a run nobody listens."""
    if var_child_runnable_config.get() is None:
        return
    dispatch_custom_event(TEST_RUN_EVENT, {"raw_output": raw_output, "passed": snapshot.passed})
