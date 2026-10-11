"""The analogical gate: is this candidate a plausible substitute at all?

Runs before ranking and is entirely deterministic. The LLM may propose an API
mapping, but the mapping is verified against the candidate's real API surface, so
what reaches the ranking is a measured coverage number rather than a claim.
"""

from __future__ import annotations

import logging
from typing import Protocol

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.models import GateResult, LibraryCandidate, RelationLabel
from candidate_retrieval.ranking.config import RankingConfig, load_ranking_config
from candidate_retrieval.services.api_surface import (
    ApiObject,
    covered_members,
    library_members,
    verify_mapping,
)

logger = logging.getLogger(__name__)


class ApiSurfaceProvider(Protocol):
    def surface(self, ref: PackageRef, *, include_imported: bool = False) -> dict: ...


class ApiMapper(Protocol):
    """Proposes, for members the candidate does not expose by name, the API that replaces each."""

    def propose(
        self,
        source: PackageRef,
        candidate: PackageRef,
        members: list[str],
        surface: dict[str, ApiObject],
    ) -> dict[str, str]: ...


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


class DependencyGraph(Protocol):
    def dependency_names(self, ref: PackageRef) -> set[str]:
        """Every transitive dependency of the release; empty when unknown."""


class ReleaseAdvisories(Protocol):
    def drop_reasons(self, ref: PackageRef) -> list[str]: ...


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
        advisories: ReleaseAdvisories | None = None,
        dependencies: DependencyGraph | None = None,
        config: RankingConfig | None = None,
        mapper: ApiMapper | None = None,
    ):
        self._ecosystem = ecosystem
        self._api_surface = api_surface
        self._members = list(source_members)
        self._prior = prior or EmptyPrior()
        self._health = health or AssumeHealthy()
        self._advisories = advisories
        self._dependencies = dependencies
        self._config = config or load_ranking_config()
        self._mapper = mapper
        self._members_by_source: dict[PackageRef, list[str]] = {}

    def evaluate(
        self, source: PackageRef, candidates: list[LibraryCandidate]
    ) -> list[LibraryCandidate]:
        """Every candidate with its `GateResult`, the dropped ones included."""
        return [self._evaluate(source, candidate) for candidate in candidates]

    def apply(
        self, source: PackageRef, candidates: list[LibraryCandidate]
    ) -> list[LibraryCandidate]:
        evaluated = self.evaluate(source, candidates)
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

        if self._advisories is not None:
            drop_reasons.extend(self._advisories.drop_reasons(candidate.ref))

        if candidate.kind == "substitution" and self._depends_on(candidate.ref, source):
            drop_reasons.append(f"depends on {source.name} itself")

        # Mapping costs LLM calls, so a candidate already dropped is measured by name only.
        api_coverage, measured, api_mapping = self._coverage(
            source, candidate, map_unmatched=not drop_reasons
        )
        if not measured and candidate.kind == "version":
            # A different release of the same library is analogical by construction —
            # OSV proposed it precisely because it is the same package. Coverage here
            # would only quantify breaking changes, so an unextractable surface (an
            # old release with no wheel for the running interpreter, say) must not
            # eliminate the one candidate known to close the advisory.
            logger.info(
                "%s: API surface unavailable; keeping the version candidate unmeasured",
                candidate.ref,
            )
        elif api_coverage < self._config.min_coverage:
            drop_reasons.append(
                f"API coverage {api_coverage:.2f} below {self._config.min_coverage:.2f}"
            )

        prior_support = self._prior.support(
            self._ecosystem.name, source.name, candidate.ref.name
        )

        gate = GateResult(
            api_coverage=api_coverage,
            api_coverage_measured=measured,
            api_mapping=api_mapping,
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

    def _depends_on(self, candidate: PackageRef, source: PackageRef) -> bool:
        """Whether migrating to `candidate` would still install `source`: it wraps it."""
        if self._dependencies is None:
            return False
        try:
            names = self._dependencies.dependency_names(candidate)
        except Exception as exc:
            logger.warning("No dependency graph for %s (%s); not checked for %s", candidate, exc, source.name)
            return False
        return source.name in {self._ecosystem.canonical(name) for name in names}

    def _library_members(self, source: PackageRef) -> list[str]:
        """The used members as the source library's API, read once per source."""
        if source not in self._members_by_source:
            source_surface = self._api_surface.surface(source, include_imported=True)
            self._members_by_source[source] = library_members(self._members, source_surface)
        return self._members_by_source[source]

    def _coverage(
        self, source: PackageRef, candidate: LibraryCandidate, *, map_unmatched: bool = True
    ) -> tuple[float, bool, dict[str, str]]:
        """Coverage of the source's used members, whether it was measured, and the verified mapping.

        A member the candidate exposes under the same name is covered as it is; only the
        rest go to the mapper, whose proposals must exist in the candidate's surface.
        """
        surface = self._api_surface.surface(candidate.ref)
        members = self._library_members(source)
        if not surface or not members:
            return 0.0, bool(surface), {}

        named = covered_members(members, surface)
        unmatched = [member for member in members if member not in named]
        mapping: dict[str, str] = {}
        if map_unmatched and candidate.kind == "substitution" and self._mapper is not None and unmatched:
            proposed = self._mapper.propose(source, candidate.ref, unmatched, surface)
            mapping = verify_mapping(
                {member: target for member, target in proposed.items() if member in unmatched},
                surface,
            )
        return (len(named) + len(mapping)) / len(members), True, mapping
