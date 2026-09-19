"""A per-run cap on external lookups made by a ReAct agent.

The migrator prompt asks for at most two searches per unresolved API, and a
model under pressure ignores that: one pysnmp task burned a 60-minute budget on
web searches alone. This makes the rule mechanical. Past the cap the lookup
tools answer with ``budget_exhausted`` and the agent has to proceed with what it
has, which is what the prompt already tells it to do.
"""

from __future__ import annotations

import functools
import os
from typing import Any, Callable

RESEARCH_BUDGET_ENV = "MIGRATOR_RESEARCH_BUDGET"
DEFAULT_RESEARCH_BUDGET = 6


def research_budget_from_env() -> int:
    return max(0, int(os.environ.get(RESEARCH_BUDGET_ENV) or DEFAULT_RESEARCH_BUDGET))


class ResearchBudget:
    """Counts calls across every tool wrapped by the same instance."""

    def __init__(self, max_calls: int) -> None:
        self.max_calls = max_calls
        self.spent = 0

    def reset(self, max_calls: int | None = None) -> None:
        """Start a new pass; the wrapped tools keep pointing at this instance."""
        if max_calls is not None:
            self.max_calls = max_calls
        self.spent = 0

    def wrap(self, tool_fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        @functools.wraps(tool_fn)
        def guarded(*args: Any, **kwargs: Any) -> dict[str, Any]:
            if self.spent >= self.max_calls:
                return {
                    "status": "budget_exhausted",
                    "message": (
                        f"External lookups are capped at {self.max_calls} per migration pass "
                        "and the cap is spent. Proceed with the local code context and the "
                        "changelog knowledge you already have; call compute_diff for the files "
                        "that need patching."
                    ),
                }
            self.spent += 1
            return tool_fn(*args, **kwargs)

        return guarded
