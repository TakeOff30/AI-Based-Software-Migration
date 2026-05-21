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
    budget_exceeded: Literal["llm_calls", "fixer_iterations"] | None = None
    llm_calls_limit: int = 100
    fixer_iterations_limit: int = 5
    test_summary: str | None = None

    def to_legacy_validation_report(self):
        """Thin adapter for tooling that still expects ``ValidationReport``."""
        from models.migration_validator import ValidationReport

        if self.status == "success":
            return ValidationReport(
                all_passed=True,
                failures=[],
                total_tests=1,
                passed_tests=1,
                failed_tests=0,
                next_action="success",
                iteration=0,
                raw_output=self.test_summary or "",
            )
        return ValidationReport(
            all_passed=False,
            failures=[],
            total_tests=0,
            passed_tests=0,
            failed_tests=0,
            next_action="abort",
            iteration=0,
            raw_output=self.test_summary or "",
            abort_reason=self.abort_reason,
        )
