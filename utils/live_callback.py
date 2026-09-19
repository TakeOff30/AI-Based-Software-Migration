"""Live progress lines for ReAct agents.

`log_agent_actions` writes the transcript only after an invocation returns. A
task killed by the runner's deadline therefore left no trace of what the agent
had been doing for two hours. This handler writes one line per tool call and
per model call as they happen.
"""

from __future__ import annotations

from datetime import datetime
from time import perf_counter
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

from utils.event_logger import write

_INPUT_PREVIEW = 240


class LiveAgentCallback(BaseCallbackHandler):
    def __init__(self, agent_name: str) -> None:
        self._agent = agent_name
        self._tools: dict[UUID, tuple[str, float]] = {}
        self._llm_calls: dict[UUID, tuple[int, float]] = {}
        self._llm_count = 0

    def _line(self, text: str) -> None:
        write(f"  [{self._agent}] LIVE {text}  t={datetime.now().strftime('%H:%M:%S')}")

    def on_tool_start(self, serialized: dict[str, Any], input_str: str, *, run_id: UUID, **_: Any) -> None:
        name = (serialized or {}).get("name", "?")
        self._tools[run_id] = (name, perf_counter())
        preview = input_str if len(input_str) <= _INPUT_PREVIEW else input_str[:_INPUT_PREVIEW] + "..."
        self._line(f"tool_start {name}({preview})")

    def on_tool_end(self, output: Any, *, run_id: UUID, **_: Any) -> None:
        name, started = self._tools.pop(run_id, ("?", perf_counter()))
        self._line(f"tool_end {name} elapsed={perf_counter() - started:.1f}s")

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **_: Any) -> None:
        name, started = self._tools.pop(run_id, ("?", perf_counter()))
        self._line(f"tool_error {name} elapsed={perf_counter() - started:.1f}s {type(error).__name__}: {error}")

    def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], *, run_id: UUID, **_: Any) -> None:
        self._start_llm(run_id)

    def on_chat_model_start(self, serialized: dict[str, Any], messages: Any, *, run_id: UUID, **_: Any) -> None:
        self._start_llm(run_id)

    def _start_llm(self, run_id: UUID) -> None:
        self._llm_count += 1
        self._llm_calls[run_id] = (self._llm_count, perf_counter())
        self._line(f"llm_start #{self._llm_count}")

    def on_llm_end(self, response: Any, *, run_id: UUID, **_: Any) -> None:
        number, started = self._llm_calls.pop(run_id, (self._llm_count, perf_counter()))
        self._line(f"llm_end #{number} elapsed={perf_counter() - started:.1f}s")

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **_: Any) -> None:
        number, started = self._llm_calls.pop(run_id, (self._llm_count, perf_counter()))
        self._line(f"llm_error #{number} elapsed={perf_counter() - started:.1f}s {type(error).__name__}: {str(error)[:200]}")
