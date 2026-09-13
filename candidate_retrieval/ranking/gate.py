"""The analogical gate: is this candidate a plausible substitute at all?

Runs before ranking and is entirely deterministic. The LLM may propose an API
mapping, but the mapping is verified against the candidate's real API surface, so
what reaches the ranking is a measured coverage number rather than a claim.
"""

from __future__ import annotations

import logging
from typing import Callable, Protocol

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.models import GateResult, LibraryCandidate, RelationLabel
from candidate_retrieval.ranking.config import RankingConfig, load_ranking_config
from candidate_retrieval.services.api_surface import coverage, verify_mapping

logger = logging.getLogger(__name__)


class ApiSurfaceProvider(Protocol):
    def surface(self, ref: PackageRef) -> dict: ...


class PriorIndex(Protocol):
    def support(self, ecosystem: str, source: str, target: str) -> int: ...


class EmptyPrior:
    """No co-migration history available; every pair scores zero support.

    Cold-start pairs look exactly like this, which is the point: the gate must not
    depend on a candidate having been migrated to before.
    """

    def support(self, ecosystem: str, source: str, target: str) -> int:
        return 0


class PackageHealth(Protocol):
    def is_yanked(self, ref: PackageRef) -> bool: ...

    def is_typosquat(self, source: PackageRef, ref: PackageRef) -> bool: ...


class AssumeHealthy:
    def is_yanked(self, ref: PackageRef) -> bool:
        return False

    def is_typosquat(self, source: PackageRef, ref: PackageRef) -> bool:
        return False


class AnalogicalGate:
    def __init__(
        self,
        ecosystem: Ecosystem,
        *,
        api_surface: ApiSurfaceProvider,
        source_members: list[str],
        prior: PriorIndex | None = None,
        health: PackageHealth | None = None,
        config: RankingConfig | None = None,
        propose_mapping: Callable[[list[str], dict], dict[str, str]] | None = None,
    ):
        self._ecosystem = ecosystem
        self._api_surface = api_surface
        self._members = list(source_members)
        self._prior = prior or EmptyPrior()
        self._health = health or AssumeHealthy()
        self._config = config or load_ranking_config()
        self._propose_mapping = propose_mapping

    def apply(
        self, source: PackageRef, candidates: list[LibraryCandidate]
    ) -> list[LibraryCandidate]:
        evaluated = [self._evaluate(source, candidate) for candidate in candidates]
        kept = [candidate for candidate in evaluated if candidate.gate.passed]
        logger.info("Gate kept %d of %d candidates", len(kept), len(evaluated))
        return kept

    def _evaluate(self, source: PackageRef, candidate: LibraryCandidate) -> LibraryCandidate:
        drop_reasons: list[str] = []

        if candidate.relation_label is RelationLabel.UNRELATED:
            drop_reasons.append("labelled UNRELATED")

        # Version candidates come from advisory ranges, not from search, so they
        # carry no citations by construction and must not be asked for any.
        if candidate.kind == "substitution" and not candidate.evidence_ids:
            drop_reasons.append("no supporting evidence")

        yanked = self._health.is_yanked(candidate.ref)
        if yanked:
            drop_reasons.append("yanked release")

        typosquat = self._health.is_typosquat(source, candidate.ref)
        if typosquat:
            drop_reasons.append("name too close to the source package")

        api_coverage = self._coverage(candidate)
        if api_coverage < self._config.min_coverage:
            drop_reasons.append(
                f"API coverage {api_coverage:.2f} below {self._config.min_coverage:.2f}"
            )

        prior_support = self._prior.support(
            self._ecosystem.name, source.name, candidate.ref.name
        )

        gate = GateResult(
            api_coverage=api_coverage,
            prior_support=prior_support,
            evidence_count=len(candidate.evidence_ids),
            relation_label=candidate.relation_label,
            yanked=yanked,
            typosquat=typosquat,
            passed=not drop_reasons,
            drop_reasons=drop_reasons,
        )
        if drop_reasons:
            logger.info("Gate dropped %s: %s", candidate.ref.name, "; ".join(drop_reasons))
        return candidate.model_copy(update={"gate": gate})

    def _coverage(self, candidate: LibraryCandidate) -> float:
        surface = self._api_surface.surface(candidate.ref)
        if not surface:
            return 0.0

        if candidate.kind == "version":
            return coverage(self._members, surface)

        if self._propose_mapping is None:
            return coverage(self._members, surface)

        verified = verify_mapping(self._propose_mapping(self._members, surface), surface)
        return len(verified) / len(set(self._members)) if self._members else 0.0
