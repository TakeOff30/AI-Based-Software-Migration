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


class RepeatedFailingCallGuard(AgentMiddleware):
    """End the agent loop when it sends again a tool call that already failed `max_failures` times.

    A model can fall into resending one failing call: in a tweepy run the fixer sent the
    same `compute_diff` 73 times while its reasoning said the work was done. With the
    recursion limit lifted nothing else stops such a loop before the run's call budget.
    Ending the loop keeps what the agent did before it; the caller decides what comes next.
    """

    def __init__(self, max_failures: int = 3) -> None:
        super().__init__()
        self.max_failures = max_failures

    @staticmethod
    def _failures_by_call(messages: list[BaseMessage]) -> dict[str, int]:
        failed_ids = {m.tool_call_id for m in messages if isinstance(m, ToolMessage) and _failed(m)}
        counts: dict[str, int] = {}
        for message in messages:
            if isinstance(message, AIMessage):
                for call in message.tool_calls:
                    if call.get("id") in failed_ids:
                        key = _signature(call)
                        counts[key] = counts.get(key, 0) + 1
        return counts

    @hook_config(can_jump_to=["end"])
    def after_model(self, state: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return None
        failures = self._failures_by_call(messages[:-1])
        repeated = [call for call in last.tool_calls if failures.get(_signature(call), 0) >= self.max_failures]
        if not repeated:
            return None
        names = ", ".join(sorted({call["name"] for call in repeated}))
        answers: list[BaseMessage] = [
            ToolMessage(
                content=f"Not run: this exact call already failed {self.max_failures} times.",
                tool_call_id=call["id"],
                name=call.get("name"),
                status="error",
            )
            for call in last.tool_calls
        ]
        answers.append(AIMessage(content=f"Stopped: kept resending a failing {names} call."))
        return {"jump_to": "end", "messages": answers}
