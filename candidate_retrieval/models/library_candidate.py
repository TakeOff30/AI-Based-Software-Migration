from typing import Literal

from pydantic import BaseModel, Field

CandidateSource = Literal["libraries_io", "web"]


class QueryWebFindings(BaseModel):
    query: str
    libraries: list[str] = Field(default_factory=list)
    evidence_urls: list[str] = Field(default_factory=list)


class LibraryCandidate(BaseModel):
    name: str
    sources: list[CandidateSource] = Field(default_factory=list)
    score: float | None = None
    rationale: str = ""


class LibraryCandidateList(BaseModel):
    candidates: list[LibraryCandidate] = Field(default_factory=list)
