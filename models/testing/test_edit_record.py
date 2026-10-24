from typing import ClassVar, Literal

from pydantic import BaseModel, Field


class TestEditRecord(BaseModel):
    """One test-file patch seen by the test-edit gate, kept for the run's metrics."""

    __test__: ClassVar[bool] = False

    wave: int
    file_path: str
    verdict: Literal["accepted", "rejected", "forbidden"]
    reasons: list[str] = Field(default_factory=list)
    details: list[str] = Field(default_factory=list)
    diff: str = ""
