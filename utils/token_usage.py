"""Token usage accounting for a pipeline run, mirrored onto the blackboard."""

from __future__ import annotations

import threading
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import ChatGeneration, LLMResult

from models import Blackboard


class TokenUsageHandler(BaseCallbackHandler):
    """Add each chat-model response's ``usage_metadata`` to the blackboard totals.

    Counted the same way as the TimeMachine-Bench single-agent harness (sum of
    ``input_tokens`` / ``output_tokens`` per response) so the two are comparable.
    """

    def __init__(self, board: Blackboard) -> None:
        self.board = board
        self._lock = threading.Lock()

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        for generations in response.generations:
            for generation in generations:
                if not isinstance(generation, ChatGeneration):
                    continue
                usage = getattr(generation.message, "usage_metadata", None)
                if usage:
                    with self._lock:
                        self.board.input_tokens += usage.get("input_tokens", 0)
                        self.board.output_tokens += usage.get("output_tokens", 0)
