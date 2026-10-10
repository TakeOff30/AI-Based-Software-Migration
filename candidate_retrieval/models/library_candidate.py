"""Candidate shapes.

Two deliberate constraints live here. A candidate cites `evidence_ids` — corpus
`doc_id`s — instead of carrying free-text prose, so a reader can open the page the
claim came from. And its reasons are drawn from a closed label set (He et al.,
ESEC/FSE 2021) rather than written by the model, so they can be counted and
cross-checked against the deterministic metrics.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from candidate_retrieval.ecosystems import PackageRef

CandidateSource = Literal["osv", "libraries_io", "web", "prior"]
CandidateKind = Literal["version", "substitution"]


class RelationLabel(str, Enum):
    """How a web candidate relates to the source library (after AMRerank)."""

    OFFICIAL_SUCCESSOR = "OFFICIAL_SUCCESSOR"
    MODERN_REPLACEMENT = "MODERN_REPLACEMENT"
    COMPETITOR = "COMPETITOR"
    VERSION_UPGRADE = "VERSION_UPGRADE"
    UNRELATED = "UNRELATED"


class RationaleCode(str, Enum):
    """The 14 empirical migration reasons from He et al. (ESEC/FSE 2021), plus OTHER."""

    # Properties of the source library.
    NOT_MAINTAINED = "NOT_MAINTAINED"
    BUG_OR_ISSUE = "BUG_OR_ISSUE"
    SECURITY_VULNERABILITY = "SECURITY_VULNERABILITY"
    # Properties of the target library.
    USABILITY = "USABILITY"
    FEATURE = "FEATURE"
    PERFORMANCE = "PERFORMANCE"
    SIZE_COMPLEXITY = "SIZE_COMPLEXITY"
    POPULARITY = "POPULARITY"
    STABILITY_MATURITY = "STABILITY_MATURITY"
    ACTIVITY = "ACTIVITY"
    # Properties of the depending project.
    INTEGRATION = "INTEGRATION"
    SIMPLIFICATION = "SIMPLIFICATION"
    LICENSE = "LICENSE"
    ORGANIZATION_INFLUENCE = "ORGANIZATION_INFLUENCE"
    OTHER = "OTHER"


#: Codes a model may not assert on its own: each is only valid when the matching
#: deterministic signal says so, which is enforced by `ranking.gate`.
METRIC_BACKED_CODES = frozenset(
    {
        RationaleCode.SECURITY_VULNERABILITY,
        RationaleCode.NOT_MAINTAINED,
        RationaleCode.LICENSE,
    }
)


class Evidence(BaseModel):
    """One page an agent read. `doc_id` resolves inside the frozen corpus."""

    id: str
    url: str
    title: str = ""
    snippet: str = ""
    doc_id: str | None = None


class WebCandidate(BaseModel):
    """What the orchestrator is allowed to return: a name, a label, and citations."""

    name: str
    version: str | None = None
    relation_label: RelationLabel = RelationLabel.COMPETITOR
    evidence_ids: list[str] = Field(default_factory=list)


class WebCandidateSet(BaseModel):
    candidates: list[WebCandidate] = Field(default_factory=list)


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
    rationale_codes: list[RationaleCode] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)

    @property
    def key(self) -> tuple[str, str | None]:
        """Deduplication key: a package and a version are one candidate."""
        return (self.ref.name, self.ref.version)


class LibraryCandidateList(BaseModel):
    candidates: list[LibraryCandidate] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


class QueryWebFindings(BaseModel):
    """One `library_search` assignment's result."""

    query: str
    candidates: list[WebCandidate] = Field(default_factory=list)
