from typing import Literal

from pydantic import BaseModel, Field

from .test_failure import TestFailure

TestFailureKind = Literal["none", "collection", "test_failure", "timeout", "error"]


class TestRunSnapshot(BaseModel):
    status: Literal["success", "failure", "error", "timeout"]
    passed: bool
    failures: list[TestFailure] = Field(default_factory=list)
    raw_output_tail: str = ""
    total_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
    collection_errors: int = 0
    failure_kind: TestFailureKind = "none"
