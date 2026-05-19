from pydantic import BaseModel, Field

from candidate_retrieval.models.libraries_io_hit import LibrariesIoHit
from candidate_retrieval.models.library_candidate import (
    LibraryCandidate,
    QueryWebFindings,
)
from candidate_retrieval.models.search_queries import SearchQueries
from candidate_retrieval.models.semantic_keywords import SemanticKeywords


class CandidateRetrievalState(BaseModel):
    source_library: str = ""
    codeql_rows: list[dict[str, str]] = Field(default_factory=list)
    keywords: SemanticKeywords | None = None
    queries: SearchQueries | None = None
    libraries_io_hits: list[LibrariesIoHit] = Field(default_factory=list)
    web_findings: list[QueryWebFindings] = Field(default_factory=list)
    candidates: list[LibraryCandidate] = Field(default_factory=list)
