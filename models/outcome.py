from typing import Literal

from pydantic import BaseModel


class MigrationOutcome(BaseModel):
    status: Literal["success", "abort"]
    tests_passed: bool
    abort_reason: str | None = None
    wave: int
    reviewer_rounds: int
    fixer_iterations: int
    llm_calls: int
    input_tokens: int = 0
    output_tokens: int = 0
    budget_exceeded: Literal["llm_calls", "fixer_iterations"] | None = None
    llm_calls_limit: int = 100
    fixer_iterations_limit: int = 5
    test_summary: str | None = None
    #: Why the run stopped before its budget ran out: "no_progress" (the oracle stopped improving),
    #: "cli_timeout" (the Gemini CLI ran past its wall-clock limit and was killed).
    stop_reason: Literal["no_progress", "cli_timeout"] | None = None
    #: The subagent that was running when the budget ran out, if any.
    running_subagent: str | None = None
