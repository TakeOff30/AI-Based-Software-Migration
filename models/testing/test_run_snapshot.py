from typing import Literal

from pydantic import BaseModel, Field

from .test_failure import TestFailure

TestFailureKind = Literal["none", "collection", "test_failure", "timeout", "error"]


class OracleRun(BaseModel):
    """The oracle's part of a test round, counted apart from the project's suite."""

    passed: int = 0
    #: Failed tests plus tests that errored in setup or collection.
    failed: int = 0
    failing_ids: list[str] = Field(default_factory=list)
    failures: list[TestFailure] = Field(default_factory=list)


class TestRunSnapshot(BaseModel):
    status: Literal["success", "failure", "error", "timeout"]
    passed: bool
    failures: list[TestFailure] = Field(default_factory=list)
    raw_output_tail: str = ""
    #: The suite's short test summary (or its last lines without warnings): what the agents read.
    feedback_tail: str = ""
    total_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
    collection_errors: int = 0
    failure_kind: TestFailureKind = "none"
    oracle: OracleRun | None = None
    #: Why pytest ended before running every test (`--maxfail`, collection errors); None when it ran them all.
    stopped_early: str | None = None
    #: "maven" when the round's output is Maven's: collection errors are then compiler errors.
    build_tool: Literal["pytest", "maven"] = "pytest"
