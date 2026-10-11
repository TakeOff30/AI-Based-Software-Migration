"""Candidate shapes.

A substitute cites `evidence_ids`, the records that proposed it (a dataset entry, a
package index hit), so a reader can check why it is in the list.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from candidate_retrieval.ecosystems import PackageRef

CandidateSource = Literal["osv", "libraries_io", "prior"]
CandidateKind = Literal["version", "substitution"]


class RelationLabel(str, Enum):
    """How a candidate relates to the source library, set by the provider that proposed it."""

    MODERN_REPLACEMENT = "MODERN_REPLACEMENT"
    COMPETITOR = "COMPETITOR"
    VERSION_UPGRADE = "VERSION_UPGRADE"


class Evidence(BaseModel):
    """One record that proposed a candidate."""

    id: str
    url: str
    title: str = ""
    snippet: str = ""


class GateResult(BaseModel):
    """Why a candidate was kept or dropped before any ranking happened."""

    api_coverage: float = 0.0
    #: False when the candidate's API surface could not be extracted at all, which
    #: is a tooling limit rather than evidence against the candidate.
    api_coverage_measured: bool = True
    #: Source member -> the candidate API that replaces it, for members whose name the
    #: candidate does not have. Every target exists in the candidate's surface.
    api_mapping: dict[str, str] = Field(default_factory=dict)
    prior_support: int = 0
    evidence_count: int = 0
    relation_label: RelationLabel = RelationLabel.COMPETITOR
    yanked: bool = False
    typosquat: bool = False
    passed: bool = False
    drop_reasons: list[str] = Field(default_factory=list)


class EpssScore(BaseModel):
    """Probability of exploitation in the next 30 days, as FIRST scored it on `date`."""

    epss: float
    #: Share of all scored CVEs with a score at or below this one.
    percentile: float
    date: str


class VulnerabilityWarning(BaseModel):
    """An unfixed flaw on the recommended release. Shown to the reader, never scored."""

    id: str
    record_ids: list[str]
    #: `unknown` when no advisory record of the flaw could be evaluated.
    status: Literal["open", "unknown"]
    #: None when the flaw has no CVE id or FIRST has not scored it.
    epss: EpssScore | None = None


class CandidateFeatures(BaseModel):
    """Security and health columns, kept apart so no analysis sees only a total.

    None means the data was not available, which the score treats as neutral.
    """

    #: Packages the candidate installs that the source library does not already bring in.
    added_dependencies: int | None = None
    #: OpenSSF Scorecard checks, 0-10, of the candidate's source repository.
    scorecard_maintained: float | None = None
    scorecard_code_review: float | None = None
    scorecard_security_policy: float | None = None


class LibraryCandidate(BaseModel):
    ref: PackageRef
    kind: CandidateKind
    sources: list[CandidateSource] = Field(default_factory=list)
    relation_label: RelationLabel = RelationLabel.COMPETITOR
    gate: GateResult = Field(default_factory=GateResult)
    features: CandidateFeatures = Field(default_factory=CandidateFeatures)
    security_score: float | None = None
    warnings: list[VulnerabilityWarning] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)

    @property
    def key(self) -> tuple[str, str | None]:
        """Deduplication key: a package and a version are one candidate."""
        return (self.ref.name, self.ref.version)


class LibraryCandidateList(BaseModel):
    candidates: list[LibraryCandidate] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
