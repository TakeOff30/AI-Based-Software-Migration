"""Restrict the tools an agent is offered.

Deep Agents injects a filesystem and todo toolkit into every agent it builds, so
the orchestrator was offered eight tools of which exactly one — `task` — is part
of its job. Weaker models spent their turns on the other seven: one browsed a
hallucinated source path with `read_file`, another wrote a to-do list and stopped.

An allow-list rather than a deny-list, so a future Deep Agents release cannot
quietly reintroduce a distraction.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from langchain.agents.middleware.types import AgentMiddleware

logger = logging.getLogger(__name__)


def _tool_name(tool: Any) -> str:
    if isinstance(tool, dict):
        return str(tool.get("name", ""))
    return str(getattr(tool, "name", ""))


class ToolAllowlistMiddleware(AgentMiddleware):
    """Offer the model only the named tools.

    Must sit after every tool-injecting middleware in the stack, which is where
    `create_deep_agent` places caller-supplied middleware.
    """

    def __init__(self, allowed: set[str]):
        self._allowed = set(allowed)
        self._logged = False

    def _filter(self, request):
        kept, dropped = [], []
        for tool in request.tools:
            (kept if _tool_name(tool) in self._allowed else dropped).append(tool)

        if dropped and not self._logged:
            self._logged = True
            logger.info(
                "Tool allow-list: offering %s, withholding %s",
                sorted(_tool_name(t) for t in kept),
                sorted(_tool_name(t) for t in dropped),
            )

        missing = self._allowed - {_tool_name(t) for t in kept}
        if missing:
            # An allow-listed tool that never arrives means the agent was built
            # without it; silently offering nothing would look like model failure.
            logger.warning("Allow-listed tools not present in the request: %s", sorted(missing))

        return request.override(tools=kept)

    def wrap_model_call(self, request, handler: Callable[[Any], Any]) -> Any:
        return handler(self._filter(request))

    async def awrap_model_call(self, request, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        return await handler(self._filter(request))
