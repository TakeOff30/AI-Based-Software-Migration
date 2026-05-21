from typing import Literal

from pydantic import BaseModel, Field

from models.migration_validator.test_failure import TestFailure


class TestRunSnapshot(BaseModel):
    status: Literal["success", "failure", "error", "timeout"]
    passed: bool
    failures: list[TestFailure] = Field(default_factory=list)
    raw_output_tail: str = ""
    total_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
