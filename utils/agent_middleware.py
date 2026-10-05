"""Middleware for the pipeline's LangChain agents."""

from __future__ import annotations

import json
from typing import Any

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage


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


class RepeatedFailingCallGuard(AgentMiddleware):
    """Stop an agent that keeps resending a tool call that keeps failing.

    A model can fall into resending one failing call: in a tweepy run the fixer sent the
    same `compute_diff` 73 times while its reasoning said the work was done. With the
    recursion limit lifted nothing else stops such a loop before the run's call budget.

    ```
    call already failed max_failures times     -> block it: answer "Not run, change it or move on"
    call sent again after it was blocked        -> end the agent loop
    ```

    Blocking first keeps the round going: on certbot, ending at the first repeat left seven
    of eight files untouched. What the agent did before the stop is kept either way.
    """

    def __init__(self, max_failures: int = 3) -> None:
        super().__init__()
        self.max_failures = max_failures
        self._blocked = BLOCKED.format(failures=max_failures)

    def _history(self, messages: list[BaseMessage]) -> tuple[dict[str, int], dict[str, int]]:
        """Per call signature: times it ran and failed, times it was blocked."""
        outcome = {}
        for message in messages:
            if isinstance(message, ToolMessage):
                blocked = isinstance(message.content, str) and message.content.startswith(self._blocked)
                outcome[message.tool_call_id] = "blocked" if blocked else ("failed" if _failed(message) else "ok")
        failures: dict[str, int] = {}
        blocks: dict[str, int] = {}
        for message in messages:
            if isinstance(message, AIMessage):
                for call in message.tool_calls:
                    result = outcome.get(call.get("id"))
                    counts = blocks if result == "blocked" else failures if result == "failed" else None
                    if counts is not None:
                        key = _signature(call)
                        counts[key] = counts.get(key, 0) + 1
        return failures, blocks

    @hook_config(can_jump_to=["end"])
    def after_model(self, state: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return None
        failures, blocks = self._history(messages[:-1])
        repeated = [call for call in last.tool_calls if failures.get(_signature(call), 0) >= self.max_failures]
        if not repeated:
            return None
        if any(blocks.get(_signature(call)) for call in repeated):
            names = ", ".join(sorted({call["name"] for call in repeated}))
            answers: list[BaseMessage] = [self._answer(call, "") for call in last.tool_calls]
            answers.append(AIMessage(content=f"Stopped: kept resending a failing {names} call."))
            return {"jump_to": "end", "messages": answers}
        hint = " Change it after reading the lines again, or move on to the next change or the next file."
        return {"messages": [self._answer(call, hint) for call in repeated]}

    def _answer(self, call: dict[str, Any], hint: str) -> ToolMessage:
        return ToolMessage(content=self._blocked + hint, tool_call_id=call["id"], name=call.get("name"), status="error")
