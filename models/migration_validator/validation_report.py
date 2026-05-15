from typing import Literal
from pydantic import BaseModel, model_validator
from .test_failure import TestFailure


class ValidationReport(BaseModel):
    all_passed: bool
    failures: list[TestFailure]
    total_tests: int
    passed_tests: int
    failed_tests: int
    next_action: Literal["success", "retry", "abort"]
    iteration: int
    retry_reason: str | None = None
    abort_reason: str | None = None
    raw_output: str
    #: Prioritized playbook for CodeMigrator: themes, files to open first, link to sbom/migration spec.
    migrator_directives: str | None = None

    @model_validator(mode="after")
    def validate_consistency(self) -> "ValidationReport":
        if self.all_passed and self.next_action != "success":
            raise ValueError("all_passed=True requires next_action='success'")
        if not self.all_passed and self.next_action == "success":
            raise ValueError("next_action='success' requires all_passed=True")
        if self.next_action == "retry" and self.retry_reason is None:
            raise ValueError("retry_reason is required when next_action='retry'")
        if self.next_action == "abort" and self.abort_reason is None:
            raise ValueError("abort_reason is required when next_action='abort'")
        return self
