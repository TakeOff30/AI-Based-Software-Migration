"""Pipeline LLM-call and fixer-iteration budgets shared with the blackboard."""

from __future__ import annotations

import os
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from langchain_core.callbacks import BaseCallbackHandler

from models import Blackboard, MigrationOutcome

_PIPELINE_TOML = Path(__file__).resolve().parent.parent / "pipeline.toml"
BudgetKind = Literal["llm_calls", "fixer_iterations"]
#: Chars of the last test output kept on the outcome (the tail is at most 150 lines).
TEST_SUMMARY_MAX_CHARS = 8000


@dataclass(frozen=True)
class BudgetLimits:
    llm_calls_limit: int = 100
    fixer_iterations_limit: int = 5


class BudgetExceeded(Exception):
    """Raised when a hard pipeline budget would be exceeded."""

    def __init__(self, kind: BudgetKind, *, limits: BudgetLimits, board: Blackboard) -> None:
        self.kind = kind
        self.limits = limits
        self.board = board
        if kind == "llm_calls":
            message = (
                f"Maximum LLM calls ({limits.llm_calls_limit}) exceeded "
                f"(current count: {board.llm_calls})."
            )
        else:
            message = (
                f"Maximum fixer iterations ({limits.fixer_iterations_limit}) exceeded "
                f"(current count: {board.fixer_iterations})."
            )
        super().__init__(message)


def load_budget_limits(*, overrides: dict | None = None) -> BudgetLimits:
    """Load caps from ``[budget]`` in pipeline.toml, then env, then optional overrides."""
    llm_limit = 100
    fixer_limit = 5
    if _PIPELINE_TOML.is_file():
        with _PIPELINE_TOML.open("rb") as handle:
            data = tomllib.load(handle)
        section = data.get("budget")
        if isinstance(section, dict):
            if section.get("max_llm_calls") is not None:
                llm_limit = int(section["max_llm_calls"])
            if section.get("max_fixer_iterations") is not None:
                fixer_limit = int(section["max_fixer_iterations"])
    if os.getenv("MAX_LLM_CALLS"):
        llm_limit = int(os.environ["MAX_LLM_CALLS"])
    if os.getenv("MAX_FIXER_ITERATIONS"):
        fixer_limit = int(os.environ["MAX_FIXER_ITERATIONS"])
    if overrides:
        if overrides.get("max_llm_calls") is not None:
            llm_limit = int(overrides["max_llm_calls"])
        if overrides.get("max_fixer_iterations") is not None:
            fixer_limit = int(overrides["max_fixer_iterations"])
    return BudgetLimits(llm_calls_limit=llm_limit, fixer_iterations_limit=fixer_limit)


def load_llm_timeout_seconds(*, overrides: dict | None = None) -> float:
    """Load default httpx timeout from ``[budget].llm_timeout_seconds`` in pipeline.toml."""
    timeout = 180.0
    if _PIPELINE_TOML.is_file():
        with _PIPELINE_TOML.open("rb") as handle:
            data = tomllib.load(handle)
        section = data.get("budget")
        if isinstance(section, dict) and section.get("llm_timeout_seconds") is not None:
            timeout = float(section["llm_timeout_seconds"])
    if overrides and overrides.get("llm_timeout_seconds") is not None:
        timeout = float(overrides["llm_timeout_seconds"])
    return timeout


class BudgetTracker:
    """Sync budget counters on a blackboard and enforce hard caps."""

    def __init__(self, board: Blackboard, limits: BudgetLimits | None = None) -> None:
        self.board = board
        self.limits = limits or load_budget_limits()
        # Subagents run on LangGraph tool-node threads and share this board.
        self._lock = threading.Lock()

    def record_llm_call(self, count: int = 1) -> None:
        if count < 1:
            return
        with self._lock:
            if self.board.llm_calls + count > self.limits.llm_calls_limit:
                raise BudgetExceeded("llm_calls", limits=self.limits, board=self.board)
            self.board.llm_calls += count

    def begin_fixer_iteration(self) -> None:
        with self._lock:
            if self.board.fixer_iterations >= self.limits.fixer_iterations_limit:
                raise BudgetExceeded("fixer_iterations", limits=self.limits, board=self.board)
            self.board.fixer_iterations += 1

    def check_llm_budget(self) -> BudgetKind | None:
        if self.board.llm_calls >= self.limits.llm_calls_limit:
            return "llm_calls"
        return None

    def check_fixer_budget(self) -> BudgetKind | None:
        if self.board.fixer_iterations >= self.limits.fixer_iterations_limit:
            return "fixer_iterations"
        return None


class LlmCallBudgetHandler(BaseCallbackHandler):
    """Increment the blackboard LLM counter on each chat-model start.

    ``raise_error`` makes LangChain propagate ``BudgetExceeded`` out of the model call;
    otherwise it only logs it and the call goes ahead, so a subagent round never stops.
    """

    raise_error = True

    #: LangChain logs and swallows callback exceptions unless the handler opts in; without
    #: this a subagent went on calling the model past the cap until its recursion limit.
    raise_error = True

    def __init__(self, tracker: BudgetTracker) -> None:
        self.tracker = tracker

    def on_chat_model_start(self, *args, **kwargs) -> None:
        self.tracker.record_llm_call()


def build_budget_abort_outcome(
    board: Blackboard,
    *,
    kind: BudgetKind,
    limits: BudgetLimits | None = None,
) -> MigrationOutcome:
    limits = limits or load_budget_limits()
    if kind == "llm_calls":
        reason = f"Maximum LLM calls ({limits.llm_calls_limit}) reached."
    else:
        reason = f"Maximum fixer iterations ({limits.fixer_iterations_limit}) reached."
    last_test = board.last_test
    tests_passed = bool(last_test and last_test.passed)
    return MigrationOutcome(
        status="abort",
        tests_passed=tests_passed,
        abort_reason=reason,
        wave=board.wave,
        reviewer_rounds=board.reviewer_rounds,
        fixer_iterations=board.fixer_iterations,
        llm_calls=board.llm_calls,
        input_tokens=board.input_tokens,
        output_tokens=board.output_tokens,
        budget_exceeded=kind,
        llm_calls_limit=limits.llm_calls_limit,
        fixer_iterations_limit=limits.fixer_iterations_limit,
        test_summary=last_test.raw_output_tail[:TEST_SUMMARY_MAX_CHARS] if last_test else None,
    )


def format_budget_log_block(board: Blackboard, limits: BudgetLimits | None = None) -> str:
    limits = limits or load_budget_limits()
    return (
        "=== PIPELINE BUDGET ===\n"
        f"llm_calls={board.llm_calls}/{limits.llm_calls_limit}\n"
        f"fixer_iterations={board.fixer_iterations}/{limits.fixer_iterations_limit}\n"
        f"reviewer_rounds={board.reviewer_rounds}\n"
        f"wave={board.wave}\n"
    )


def outcome_from_budget_exc(exc: BudgetExceeded) -> MigrationOutcome:
    return build_budget_abort_outcome(exc.board, kind=exc.kind, limits=exc.limits)
