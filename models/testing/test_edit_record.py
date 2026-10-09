from typing import ClassVar, Literal

from pydantic import BaseModel, Field


class TestEditRecord(BaseModel):
    """One test-file patch seen by the test-edit gate, kept for the run's metrics."""

    __test__: ClassVar[bool] = False

    wave: int
    #: Repo-relative path of the test file.
    file_path: str
    #: accepted: applied, oracle preserved; rejected: applied then reverted; forbidden: never applied.
    verdict: Literal["accepted", "rejected", "forbidden"]
    #: Violation reason codes (``assert_changed``, ``test_removed``, ...); empty when accepted.
    reasons: list[str] = Field(default_factory=list)
    details: list[str] = Field(default_factory=list)
    #: The proposed unified diff, for manual audit of accepted edits.
    diff: str = ""
