"""Structured trace of one run: every LLM call, tool call, graph node and test round.

A LangChain callback handler is handed to `run_pipeline`, which passes it to the
orchestrator; the orchestrator forwards its callbacks to every subagent, so no agent
needs to know it is being traced. Each event becomes one JSON line in `trace.jsonl`;
the raw prompt and response text of every LLM call go to `messages/<call_id>.json`
so the full interaction log can be published.

Attribution: a call's `node` is the agent that made it, from the `lc_agent_name`
metadata the pipeline sets on every agent (`migration_orchestrator`, `fixer-agent`,
`patch-reviewer-agent`, `web-search-agent`); outside any agent it is the top-level
graph node. Subagents run with explicitly passed callbacks and so start new root
runs, which is why the parent chain alone cannot attribute them.

Rounds: `iteration` counts the orchestrator's `run_fixer` calls, one per fixer
pass. Every test run after an approved patch comes back in the output of
`run_patch_reviewer` and is recorded as a `test_round` record.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from utils.log_redaction import redact_data
from utils.pipeline_callbacks import TEST_RUN_EVENT

TRACE_FILE = "trace.jsonl"
MESSAGES_DIR = "messages"

#: Top-level nodes of the orchestrator graph, in the order they run.
PIPELINE_NODES = ("baseline_tests", "deep_orchestrator")
#: Agents that make LLM calls, as named by their `lc_agent_name` metadata.
AGENTS = ("migration_orchestrator", "web-search-agent", "fixer-agent", "patch-reviewer-agent")
#: One call of this orchestrator tool is one retry round.
ITERATION_TOOL = "run_fixer"
#: This tool applies an approved batch and returns the test result.
TEST_ROUND_TOOL = "run_patch_reviewer"
_ROUND_FIELDS = ("passed", "total_tests", "failed_tests", "collection_errors", "failure_kind", "summary", "output_tail")


class TraceRecorder:
    """Sink for trace records and message dumps of one run."""

    def __init__(self, run_dir: Path, *, run_id: str):
        self.run_id = run_id
        self._trace_path = run_dir / TRACE_FILE
        self._messages_dir = run_dir / MESSAGES_DIR
        run_dir.mkdir(parents=True, exist_ok=True)
        self._trace_path.touch()

    @property
    def run_dir(self) -> Path:
        return self._trace_path.parent

    def write_test_round(self, number: int, output: str) -> None:
        (self._trace_path.parent / f"test_round{number}.txt").write_text(output, encoding="utf-8")

    def record(self, record: dict[str, Any]) -> None:
        with self._trace_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"run_id": self.run_id, **record}, default=str) + "\n")

    def write_messages(self, call_id: str, payload: dict[str, Any]) -> None:
        self._messages_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(redact_data(payload), indent=2, default=str, ensure_ascii=False)
        (self._messages_dir / f"{call_id}.json").write_text(text, encoding="utf-8")

    def records(self) -> list[dict[str, Any]]:
        if not self._trace_path.exists():
            return []
        return [json.loads(line) for line in self._trace_path.read_text(encoding="utf-8").splitlines() if line]


@dataclass
class _Started:
    kind: str
    node: str | None
    iteration: int
    step: int | None
    started_monotonic: float
    started_at: str
    extra: dict[str, Any] = field(default_factory=dict)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _usage(message: Any) -> dict[str, int]:
    usage = getattr(message, "usage_metadata", None) or {}
    input_details = usage.get("input_token_details") or {}
    output_details = usage.get("output_token_details") or {}
    tokens_in = int(usage.get("input_tokens") or 0)
    tokens_out = int(usage.get("output_tokens") or 0)
    return {
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_cached": int(input_details.get("cache_read") or 0),
        "tokens_reasoning": int(output_details.get("reasoning") or 0),
        "tokens_total": tokens_in + tokens_out,
    }


def _served_model(message: Any, response: LLMResult) -> str | None:
    metadata = getattr(message, "response_metadata", None) or {}
    llm_output = response.llm_output or {}
    return metadata.get("model_name") or metadata.get("model") or llm_output.get("model_name")


def _response_text(response: LLMResult) -> tuple[Any, str]:
    """(message or None, text) of the first generation."""
    if not response.generations or not response.generations[0]:
        return None, ""
    generation = response.generations[0][0]
    message = getattr(generation, "message", None)
    text = generation.text or (getattr(message, "content", "") if message is not None else "")
    return message, str(text)


def _tool_payload(output: Any) -> dict[str, Any]:
    """The dict an orchestrator tool returned, whether LangChain wrapped it or not."""
    if isinstance(output, dict):
        return output
    content = getattr(output, "content", output)
    if isinstance(content, dict):
        return content
    try:
        parsed = json.loads(str(content))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _prompt_entry(message: Any) -> dict[str, Any]:
    """One message as saved: with the links (tool calls, tool call id) a replay needs."""
    entry: dict[str, Any] = {"type": getattr(message, "type", type(message).__name__), "content": getattr(message, "content", str(message))}
    if getattr(message, "tool_calls", None):
        entry["tool_calls"] = message.tool_calls
    if getattr(message, "tool_call_id", None):
        entry["tool_call_id"] = message.tool_call_id
        entry["name"] = getattr(message, "name", None)
    return entry


class TraceCallbackHandler(BaseCallbackHandler):
    """Turns LangChain callback events into `llm_call`, `tool_call` and `node_span` records."""

    raise_error = False

    def __init__(
        self,
        recorder: TraceRecorder,
        *,
        node_names: Iterable[str] = PIPELINE_NODES,
        iteration_tool: str = ITERATION_TOOL,
        test_round_tool: str = TEST_ROUND_TOOL,
    ):
        super().__init__()
        self._recorder = recorder
        self._node_names = frozenset(node_names)
        self._iteration_tool = iteration_tool
        self._test_round_tool = test_round_tool
        self._parents: dict[UUID, UUID | None] = {}
        self._node_runs: dict[UUID, str] = {}
        self._started: dict[UUID, _Started] = {}
        self.iteration = 0
        self._test_rounds = 0
        #: Full output of the test run the pipeline last reported (`TEST_RUN_EVENT`).
        self._test_run_output: str | None = None

    # -- attribution helpers ------------------------------------------------

    @property
    def recorder(self) -> TraceRecorder:
        """For a harness that records its own calls (Gemini CLI) rather than through callbacks."""
        return self._recorder

    def _remember(self, run_id: UUID, parent_run_id: UUID | None) -> None:
        self._parents[run_id] = parent_run_id

    def _node_for(self, run_id: UUID | None) -> str | None:
        seen: set[UUID] = set()
        while run_id is not None and run_id not in seen:
            seen.add(run_id)
            if run_id in self._node_runs:
                return self._node_runs[run_id]
            run_id = self._parents.get(run_id)
        return None

    def _start(self, kind: str, run_id: UUID, parent_run_id: UUID | None, metadata: dict | None, **extra: Any) -> None:
        self._remember(run_id, parent_run_id)
        step = (metadata or {}).get("langgraph_step")
        agent = (metadata or {}).get("lc_agent_name")
        self._started[run_id] = _Started(
            kind=kind,
            node=agent if isinstance(agent, str) and agent else self._node_for(run_id),
            iteration=self.iteration,
            step=int(step) if step is not None else None,
            started_monotonic=time.perf_counter(),
            started_at=_now_iso(),
            extra=extra,
        )

    def _finish(self, run_id: UUID, **fields: Any) -> _Started | None:
        started = self._started.pop(run_id, None)
        if started is None:
            return None
        latency_ms = int((time.perf_counter() - started.started_monotonic) * 1000)
        self._recorder.record(
            {
                "kind": started.kind,
                "call_id": str(run_id),
                "node": started.node,
                "iteration": started.iteration,
                "step": started.step,
                "started_at": started.started_at,
                "latency_ms": latency_ms,
                **fields,
            }
        )
        return started

    # -- graph nodes ----------------------------------------------------------

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, tags=None, metadata=None, **kwargs):
        self._remember(run_id, parent_run_id)
        name = kwargs.get("name") or (serialized or {}).get("name") or (metadata or {}).get("langgraph_node")
        if name not in self._node_names or self._node_for(parent_run_id) is not None:
            return
        self._node_runs[run_id] = name
        self._start("node_span", run_id, parent_run_id, metadata)
        # `_start` resolved the node before this run was registered; fix it up.
        self._started[run_id].node = name

    def on_chain_end(self, outputs, *, run_id, **kwargs):
        if run_id in self._node_runs:
            self._finish(run_id, ok=True)

    def on_chain_error(self, error, *, run_id, **kwargs):
        if run_id in self._node_runs:
            self._finish(run_id, ok=False, error=f"{type(error).__name__}: {error}")

    # -- LLM calls --------------------------------------------------------------

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, tags=None, metadata=None, **kwargs):
        prompt = [_prompt_entry(m) for batch in messages for m in batch]
        self._start("llm_call", run_id, parent_run_id, metadata, prompt=prompt)

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, tags=None, metadata=None, **kwargs):
        self._start("llm_call", run_id, parent_run_id, metadata, prompt=[{"type": "text", "content": p} for p in prompts])

    def on_llm_end(self, response: LLMResult, *, run_id, **kwargs):
        message, text = _response_text(response)
        fields = {"ok": True, "served_model": _served_model(message, response), **_usage(message)}
        started = self._finish(run_id, **fields)
        if started is not None:
            tool_calls = getattr(message, "tool_calls", None) or []
            self._recorder.write_messages(
                str(run_id),
                {
                    "node": started.node,
                    "iteration": started.iteration,
                    "prompt": started.extra.get("prompt", []),
                    "response": text,
                    "reasoning": (getattr(message, "additional_kwargs", None) or {}).get("reasoning_content"),
                    "tool_calls": tool_calls,
                },
            )

    def on_llm_error(self, error, *, run_id, **kwargs):
        self._finish(run_id, ok=False, error=f"{type(error).__name__}: {error}", **_usage(None))

    # -- tool calls ---------------------------------------------------------------

    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, tags=None, metadata=None, inputs=None, **kwargs):
        name = kwargs.get("name") or (serialized or {}).get("name") or "tool"
        if name == self._iteration_tool:
            self.iteration += 1
        self._start("tool_call", run_id, parent_run_id, metadata, tool_name=name, input_chars=len(input_str or ""))

    def on_tool_end(self, output, *, run_id, **kwargs):
        started = self._started.get(run_id)
        extra = started.extra if started else {}
        payload = _tool_payload(output)
        failed = payload.get("status") == "error"
        error = {"error": str(payload.get("message") or payload.get("reason") or "error")} if failed else {}
        self._finish(run_id, ok=not failed, output_chars=len(str(output)), **error, **extra)
        if started is not None and extra.get("tool_name") == self._test_round_tool:
            self._record_test_round(output, started)

    def on_custom_event(self, name, data, *, run_id, **kwargs):
        if name == TEST_RUN_EVENT and isinstance(data, dict):
            self._test_run_output = str(data.get("raw_output") or "")

    def _record_test_round(self, output: Any, started: _Started) -> None:
        validation = _tool_payload(output).get("validation") or {}
        full_output, self._test_run_output = self._test_run_output, None
        if not validation.get("tests_ran"):
            return
        self._test_rounds += 1
        self._recorder.write_test_round(self._test_rounds, full_output or str(validation.get("output_tail") or ""))
        self._recorder.record(
            {
                "kind": "test_round",
                "iteration": started.iteration,
                "started_at": started.started_at,
                **{key: validation.get(key) for key in _ROUND_FIELDS},
            }
        )

    def on_tool_error(self, error, *, run_id, **kwargs):
        started = self._started.get(run_id)
        extra = started.extra if started else {}
        self._finish(run_id, ok=False, error=f"{type(error).__name__}: {error}", **extra)
