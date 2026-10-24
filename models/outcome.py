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
    stop_reason: Literal["no_progress", "cli_timeout"] | None = None
    running_subagent: str | None = None
