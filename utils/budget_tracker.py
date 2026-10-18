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
    #: Most model calls one fixer round may make; None leaves only the remaining budget as its bound.
    fixer_round_max_calls: int | None = None
    #: Calls kept on top of one patch review, so a round never starts that leaves no room to review it.
    reserve_margin_calls: int = 10
    #: What one patch review is assumed to cost until one was measured in this run.
    reviewer_estimate_calls: int = 15
    #: Test rounds in a row without more oracle passes after which the run stops; 0 never stops.
    no_progress_rounds: int = 3


#: A fixer round with fewer calls left cannot read the failing code and edit it.
MIN_FIXER_ROUND_CALLS = 5


class NoProgress(Exception):
    """No measure improved for `rounds` test rounds in a row: more rounds would only spend the budget."""

    def __init__(self, board: Blackboard, *, rounds: int) -> None:
        self.board = board
        self.rounds = rounds
        super().__init__(f"No measure improved in the last {rounds} test rounds; the run stopped.")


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


def _env_int(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else None


def load_budget_limits(*, overrides: dict | None = None) -> BudgetLimits:
    """Load caps from ``[budget]`` in pipeline.toml, then env, then optional overrides.

    Round cap, reserve and no-progress stop come from the environment only
    (``FIXER_ROUND_MAX_CALLS``, ``LLM_RESERVE_MARGIN_CALLS``, ``REVIEWER_ESTIMATE_CALLS``, ``NO_PROGRESS_ROUNDS``).
    """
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
    defaults = BudgetLimits()
    margin, estimate, no_progress = (
        _env_int("LLM_RESERVE_MARGIN_CALLS"), _env_int("REVIEWER_ESTIMATE_CALLS"), _env_int("NO_PROGRESS_ROUNDS")
    )
    return BudgetLimits(
        llm_calls_limit=llm_limit,
        fixer_iterations_limit=fixer_limit,
        fixer_round_max_calls=_env_int("FIXER_ROUND_MAX_CALLS"),
        reserve_margin_calls=defaults.reserve_margin_calls if margin is None else margin,
        reviewer_estimate_calls=defaults.reviewer_estimate_calls if estimate is None else estimate,
        no_progress_rounds=defaults.no_progress_rounds if no_progress is None else no_progress,
    )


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

    def reserve(self) -> int:
        """Calls kept back for one more patch review: the dearest review so far, else the estimate, plus a margin."""
        review = max(self.board.reviewer_pass_calls, default=self.limits.reviewer_estimate_calls)
        return review + self.limits.reserve_margin_calls

    def next_fixer_round_cap(self) -> int:
        """Calls the next fixer round may make: the round cap within what the reserve leaves; 0 when too few."""
        available = self.limits.llm_calls_limit - self.board.llm_calls - self.reserve()
        if self.limits.fixer_round_max_calls is not None:
            available = min(available, self.limits.fixer_round_max_calls)
        return available if available >= MIN_FIXER_ROUND_CALLS else 0

    def rounds_without_progress(self) -> int:
        """Test rounds since one last set a new best on any measure: more oracle or project tests passing,
        fewer collection errors, fewer outgoing-library uses left. The baseline counts as the start, except
        for collection errors: it fails before collecting (dspy's conftest is one error, a module that does
        not build is one), so only the rounds' own counts compare.

        Oracle passes alone are not enough: dspy's oracle cannot even load until every outgoing import on
        the package's import path is gone, which takes several rounds that clear imports and pass nothing.
        """
        history = list(self.board.round_progress)
        baseline = self.board.baseline
        if baseline is not None:
            oracle = baseline.oracle.passed if baseline.oracle else 0
            suite, collection, remaining = baseline.passed_tests, None, None
        elif history:
            first = history.pop(0)
            oracle, suite = first.oracle_passed, first.suite_passed
            collection, remaining = first.collection_errors, first.remaining_removed
        else:
            return 0
        since = 0
        for measured in history:
            improved = (
                measured.oracle_passed > oracle
                or measured.suite_passed > suite
                or (collection is not None and measured.collection_errors < collection)
                or (measured.remaining_removed is not None and (remaining is None or measured.remaining_removed < remaining))
            )
            oracle, suite = max(oracle, measured.oracle_passed), max(suite, measured.suite_passed)
            collection = measured.collection_errors if collection is None else min(collection, measured.collection_errors)
            if measured.remaining_removed is not None:
                remaining = measured.remaining_removed if remaining is None else min(remaining, measured.remaining_removed)
            since = 0 if improved else since + 1
        return since

    def check_progress(self) -> None:
        """Raise `NoProgress` after `no_progress_rounds` test rounds that improved no measure."""
        rounds = self.limits.no_progress_rounds
        if rounds and self.rounds_without_progress() >= rounds:
            raise NoProgress(self.board, rounds=rounds)

    def status(self) -> dict[str, int | float | None]:
        """What the orchestrator is shown of its budget."""
        board, limits = self.board, self.limits
        rounds, reviews = board.fixer_round_calls, board.reviewer_pass_calls
        return {
            "llm_calls": board.llm_calls,
            "llm_calls_limit": limits.llm_calls_limit,
            "llm_calls_remaining": max(limits.llm_calls_limit - board.llm_calls, 0),
            "fixer_iterations": board.fixer_iterations,
            "fixer_iterations_limit": limits.fixer_iterations_limit,
            "fixer_rounds_measured": len(rounds),
            "avg_calls_per_fixer_round": round(sum(rounds) / len(rounds)) if rounds else None,
            "avg_calls_per_review": round(sum(reviews) / len(reviews)) if reviews else None,
            "reserve": self.reserve(),
            "next_fixer_round_cap": self.next_fixer_round_cap(),
            "test_rounds_without_progress": self.rounds_without_progress(),
            "no_progress_rounds": limits.no_progress_rounds or None,
        }


class LlmCallBudgetHandler(BaseCallbackHandler):
    """Increment the blackboard LLM counter on each chat-model start.

    ``raise_error`` makes LangChain propagate ``BudgetExceeded`` out of the model call;
    otherwise it only logs it and the call goes ahead, so a subagent round never stops.
    """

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
        test_summary=test_summary(board),
        running_subagent=board.running_subagent,
    )


def test_summary(board: Blackboard) -> str | None:
    """The end of the last test output: its summary and the last failures are at the end."""
    last_test = board.last_test
    return last_test.raw_output_tail[-TEST_SUMMARY_MAX_CHARS:] if last_test else None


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
