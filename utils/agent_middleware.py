"""Middleware for the pipeline's LangChain agents."""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Literal

import httpx
from langchain.agents.middleware import AgentMiddleware, ModelResponse, hook_config
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage


def is_retryable_model_error(exc: Exception) -> bool:
    """Network failures, timeouts, rate limits and server errors of the model provider.

    A budget stop (`BudgetExceeded`) or a bad request is never retried.
    """
    from utils.agent_utils import is_transient_provider_error

    if isinstance(exc, (httpx.TransportError, ProviderErrorReply)):
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and (status == 429 or status >= 500):
        return True
    return type(exc).__name__ in ("APITimeoutError", "APIConnectionError", "NoResponseError") or is_transient_provider_error(exc)


class ProviderErrorReply(Exception):
    """The provider answered with finish_reason 'error' instead of raising (OpenRouter + Gemini)."""


def _raise_on_error_reply(response: Any) -> Any:
    messages = getattr(response, "result", None) or [response]
    if any(isinstance(m, AIMessage) and m.response_metadata.get("finish_reason") == "error" for m in messages):
        raise ProviderErrorReply("the provider returned an empty reply with finish_reason 'error'")
    return response


class TransientModelRetry(AgentMiddleware):
    """Retry a model call that failed on the provider's side; let every other error through.

    ```
    try the call; on a retryable error, or a reply the provider marks finish_reason 'error',
    wait (initial_delay, doubling) and try again
    still failing after max_retries  -> answer with an AI message naming the error (ends the loop),
                                        or raise with on_exhausted="raise" (the orchestrator: a
                                        provider that stays down must fail the run)
    any other error (BudgetExceeded) -> raise
    ```

    Ending quietly keeps the agent's work: a certbot fixer round lost the edits of three
    files to one 180 s read timeout. LangChain's `ModelRetryMiddleware` cannot be used: with
    `on_failure="continue"` it also turns errors it does not retry into a reply, which would
    swallow the budget stop.
    """

    def __init__(
        self,
        *,
        max_retries: int = 2,
        initial_delay: float = 5.0,
        max_delay: float = 60.0,
        on_exhausted: Literal["reply", "raise"] = "reply",
    ) -> None:
        super().__init__()
        self.on_exhausted = on_exhausted
        self.max_retries = max_retries
        self.initial_delay = initial_delay
        self.max_delay = max_delay

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        delay = self.initial_delay
        for attempt in range(self.max_retries + 1):
            try:
                return _raise_on_error_reply(handler(request))
            except Exception as exc:
                if not is_retryable_model_error(exc):
                    raise
                if attempt == self.max_retries:
                    if self.on_exhausted == "raise":
                        raise
                    return ModelResponse(result=[AIMessage(
                        content=f"Model call failed after {attempt + 1} attempts: {type(exc).__name__}: {exc}"
                    )])
                time.sleep(delay)
                delay = min(delay * 2, self.max_delay)
        raise AssertionError("unreachable")


def _failed(message: ToolMessage) -> bool:
    if message.status == "error":
        return True
    try:
        payload = json.loads(message.content) if isinstance(message.content, str) else None
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("status") == "error"


def _signature(call: dict[str, Any]) -> str:
    return json.dumps([call.get("name"), call.get("args")], sort_keys=True, default=str)


BLOCKED = "Not run: this exact call already failed {failures} times."
CHANGE_OR_MOVE_ON = " Change it after reading the lines again, or move on to the next change or the next file."


class RepeatedFailingCallGuard(AgentMiddleware):
    """Stop an agent that keeps resending a tool call that keeps failing.

    A model can fall into resending one failing call: in a tweepy run the fixer sent the
    same `compute_diff` 73 times while its reasoning said the work was done. With the
    recursion limit lifted nothing else stops such a loop before the run's call budget.

    ```
    call already counted max_failures times     -> block it: answer "Not run" + hint
    call sent again after it was blocked        -> end the agent loop
    ```

    Blocking first keeps the round going: on certbot, ending at the first repeat left seven
    of eight files untouched. What the agent did before the stop is kept either way.
    """

    def __init__(self, max_failures: int = 3, *, hint: str = CHANGE_OR_MOVE_ON) -> None:
        super().__init__()
        self.max_failures = max_failures
        self.hint = hint
        self._blocked = self._blocked_text()

    def _blocked_text(self) -> str:
        return BLOCKED.format(failures=self.max_failures)

    def _counts(self, message: ToolMessage) -> bool:
        """Whether this result counts towards blocking the call that produced it."""
        return _failed(message)

    def _history(self, messages: list[BaseMessage]) -> tuple[dict[str, int], dict[str, int]]:
        """Per call signature: times it ran with a counted result, times it was blocked."""
        outcome = {}
        for message in messages:
            if isinstance(message, ToolMessage):
                blocked = isinstance(message.content, str) and message.content.startswith(self._blocked)
                outcome[message.tool_call_id] = "blocked" if blocked else ("counted" if self._counts(message) else "ok")
        counted: dict[str, int] = {}
        blocks: dict[str, int] = {}
        for message in messages:
            if isinstance(message, AIMessage):
                for call in message.tool_calls:
                    result = outcome.get(call.get("id"))
                    counts = blocks if result == "blocked" else counted if result == "counted" else None
                    if counts is not None:
                        key = _signature(call)
                        counts[key] = counts.get(key, 0) + 1
        return counted, blocks

    @hook_config(can_jump_to=["end"])
    def after_model(self, state: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return None
        counted, blocks = self._history(messages[:-1])
        repeated = [call for call in last.tool_calls if counted.get(_signature(call), 0) >= self.max_failures]
        if not repeated:
            return None
        if any(blocks.get(_signature(call)) for call in repeated):
            names = ", ".join(sorted({call["name"] for call in repeated}))
            answers: list[BaseMessage] = [self._answer(call, "") for call in last.tool_calls]
            answers.append(AIMessage(content=f"Stopped: kept resending a {names} call."))
            return {"jump_to": "end", "messages": answers}
        return {"messages": [self._answer(call, self.hint) for call in repeated]}

    def _answer(self, call: dict[str, Any], hint: str) -> ToolMessage:
        return ToolMessage(content=self._blocked + hint, tool_call_id=call["id"], name=call.get("name"), status="error")


class RepeatedCallGuard(RepeatedFailingCallGuard):
    """For an agent whose tools only read: no exact call runs twice, whatever it returned.

    A read gives the same answer the second time, so the repeat only grows the context: the
    web-search agent re-read the same five pages on every turn, 7k tokens each time.
    """

    def __init__(self, *, hint: str) -> None:
        super().__init__(max_failures=1, hint=hint)

    def _blocked_text(self) -> str:
        return "Not run: this exact call was already made; its result is above."

    def _counts(self, message: ToolMessage) -> bool:
        return True


def _tool_name(tool: Any) -> str | None:
    if isinstance(tool, dict):
        return tool.get("name") or (tool.get("function") or {}).get("name")
    return getattr(tool, "name", None)


class OwnSystemPrompt(AgentMiddleware):
    """Send the model exactly `prompt` as its system message.

    `create_deep_agent` appends its base prompt ("You are a deep agent ...") and a section per
    built-in tool (`write_todos`, the filesystem tools, `task` with a general-purpose subagent) to
    every call, although `OfferedTools` never offers those tools: the orchestrator was told to use
    tools it does not have.
    """

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self.prompt = prompt

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return handler(request.override(system_message=SystemMessage(content=self.prompt)))


class OfferedTools(AgentMiddleware):
    """Offer the model only the named tools on every call.

    `create_deep_agent` always adds its own tools (filesystem, `execute`, `task`,
    `write_todos`) and has no switch to leave them out. The orchestrator's prompt forbids
    them, yet their presence made Gemini 2.5 Flash-Lite send malformed tool calls in 7 of 8
    turns; with only the orchestrator's own tools, 0 of 8.
    """

    def __init__(self, names: set[str]) -> None:
        super().__init__()
        self.names = frozenset(names)

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return handler(request.override(tools=[t for t in request.tools if _tool_name(t) in self.names]))


class ModelCallCap(AgentMiddleware):
    """End an agent's loop once it has made `limit - held_back` model calls; a repair turn may use the rest.

    ```
    before each model call:
        calls so far >= allowed  -> end the loop with a note; `hit` is set
        else                     -> count the call
    allowed = limit - held_back, or limit once `repairing` is set
    ```

    The fixer's round cap: the first dspy run spent ~120 calls per round and its last round started with 47
    calls left and ended with nothing. The calls held back let the step-cap repair turn turn what was read
    into edits. One instance spans a whole round (retry passes and the repair turn included).
    """

    def __init__(self, limit: int, *, held_back: int = 0) -> None:
        super().__init__()
        self.limit = limit
        self.held_back = min(held_back, max(limit - 1, 0))
        self.calls = 0
        self.hit = False
        self.repairing = False

    @property
    def allowed(self) -> int:
        return self.limit if self.repairing else self.limit - self.held_back

    @hook_config(can_jump_to=["end"])
    def before_model(self, state: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
        if self.calls >= self.allowed:
            self.hit = True
            return {
                "jump_to": "end",
                "messages": [AIMessage(content=f"Stopped: this round's {self.limit} model calls are used up.")],
            }
        self.calls += 1
        return None
