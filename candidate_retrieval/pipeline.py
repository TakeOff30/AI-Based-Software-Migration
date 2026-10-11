"""Assembles candidates from every provider, then hands them to the gate and ranker.

Each provider turns one data source into candidates plus the evidence they cite.
No provider ranks: ordering is a deterministic function of security metrics
applied afterwards.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Iterable, Protocol

from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.models import (
    Evidence,
    LibraryCandidate,
    LibraryCandidateList,
    VulnerabilityWarning,
)
from candidate_retrieval.ranking.features import FeatureCollector

logger = logging.getLogger(__name__)


class CandidateProvider(Protocol):
    """One source of candidates. Returns them with the `Evidence` their ids point to."""

    def candidates(self, source: PackageRef) -> LibraryCandidateList: ...


class LatestRelease(Protocol):
    def latest_version(self, name: str) -> str | None: ...


class CandidateGate(Protocol):
    """Decides which candidates are plausible substitutes, before any ranking."""

    def evaluate(
        self, source: PackageRef, candidates: list[LibraryCandidate]
    ) -> list[LibraryCandidate]:
        """Every candidate, each carrying its `GateResult`."""
        ...


class ReleaseWarnings(Protocol):
    def warnings(self, ref: PackageRef) -> list[VulnerabilityWarning]: ...


class CandidateRanker(Protocol):
    """Orders gated candidates. Deterministic by construction."""

    def rank(self, candidates: list[LibraryCandidate]) -> list[LibraryCandidate]: ...


def merge_by_key(found: Iterable[LibraryCandidateList]) -> LibraryCandidateList:
    """One candidate per (name, version), citing everything that named it.

    The first provider to name a candidate sets its kind and relation label.
    """
    merged: dict[tuple[str, str | None], LibraryCandidate] = {}
    evidence: dict[str, Evidence] = {}
    for candidate_list in found:
        for item in candidate_list.evidence:
            evidence.setdefault(item.id, item)
        for candidate in candidate_list.candidates:
            existing = merged.get(candidate.key)
            if existing is None:
                merged[candidate.key] = candidate
                continue
            merged[candidate.key] = existing.model_copy(
                update={
                    "sources": list(dict.fromkeys(existing.sources + candidate.sources)),
                    "evidence_ids": list(
                        dict.fromkeys(existing.evidence_ids + candidate.evidence_ids)
                    ),
                }
            )
    return LibraryCandidateList(candidates=list(merged.values()), evidence=list(evidence.values()))


@dataclass
class PipelineTrace:
    """Every stage's output for one source, for evaluation and debugging."""

    generated: LibraryCandidateList
    #: Every generated candidate with its gate result, kept or dropped.
    evaluated: list[LibraryCandidate]
    ranked: list[LibraryCandidate]


class CandidateRetrievalPipeline:
    def __init__(
        self,
        *,
        providers: list[CandidateProvider],
        releases: LatestRelease,
        gate: CandidateGate,
        features: FeatureCollector,
        ranker: CandidateRanker,
        advisories: ReleaseWarnings,
    ):
        self._providers = list(providers)
        self._releases = releases
        self._gate = gate
        self._features = features
        self._ranker = ranker
        self._advisories = advisories

    def _pin(self, candidate: LibraryCandidate) -> LibraryCandidate:
        """Pin an unversioned candidate to its latest release, so its metrics can be measured.

        Without a version no advisory, dependency or Scorecard lookup applies, and an
        unmeasured candidate would score as perfectly safe.
        """
        if candidate.ref.version is not None:
            return candidate
        try:
            latest = self._releases.latest_version(candidate.ref.name)
        except Exception as exc:
            logger.warning("No latest release for %s (%s); left unpinned", candidate.ref.name, exc)
            return candidate
        if latest is None:
            return candidate
        return candidate.model_copy(update={"ref": replace(candidate.ref, version=latest)})

    def _generate(self, source: PackageRef) -> LibraryCandidateList:
        # Pinned per provider, before the merge, so a name one provider gives bare and
        # another gives at its latest version ends up as one candidate.
        return merge_by_key(
            found.model_copy(update={"candidates": [self._pin(c) for c in found.candidates]})
            for found in (provider.candidates(source) for provider in self._providers)
        )

    def trace(self, source: PackageRef) -> PipelineTrace:
        generated = self._generate(source)
        logger.info(
            "Generated %d candidates before gating for %s", len(generated.candidates), source.name
        )

        evaluated = self._gate.evaluate(source, generated.candidates)
        kept = [candidate for candidate in evaluated if candidate.gate.passed]
        logger.info("Gate kept %d of %d candidates", len(kept), len(evaluated))
        # Metrics are collected only for survivors: the gate answers "is this a
        # substitute at all", which no security number can decide.
        measured = self._features.annotate(source, kept)
        return PipelineTrace(
            generated=generated, evaluated=evaluated, ranked=self._ranker.rank(measured)
        )

    def run(self, source: PackageRef, *, top_k: int = 10) -> LibraryCandidateList:
        trace = self.trace(source)
        # Warnings only for what the reader sees: each one costs an EPSS lookup per CVE.
        top = [
            candidate.model_copy(update={"warnings": self._advisories.warnings(candidate.ref)})
            for candidate in trace.ranked[:top_k]
        ]
        cited = {evidence_id for candidate in top for evidence_id in candidate.evidence_ids}
        return LibraryCandidateList(
            candidates=top,
            evidence=[item for item in trace.generated.evidence if item.id in cited],
        )
