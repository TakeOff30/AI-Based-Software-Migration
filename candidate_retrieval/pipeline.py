"""Assembles candidates from every source, then hands them to the gate and ranker.

Candidate generation is deliberately split in two. Safer versions of the same
library are a computation over OSV ranges. Substitutes come from web discovery,
which is where the cold-start claim lives. Neither stage ranks: ordering is a
deterministic function of security metrics applied afterwards.
"""

from __future__ import annotations

import logging
from typing import Protocol

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.models import (
    LibrariesIoHit,
    LibraryCandidate,
    LibraryCandidateList,
    RelationLabel,
    SearchQueries,
    WebCandidate,
)
from candidate_retrieval.ranking.features import FeatureCollector
from candidate_retrieval.run import discover_web_candidates
from candidate_retrieval.services.osv import OSVService

logger = logging.getLogger(__name__)


class CandidateGate(Protocol):
    """Decides which candidates are plausible substitutes, before any ranking."""

    def apply(
        self, source: PackageRef, candidates: list[LibraryCandidate]
    ) -> list[LibraryCandidate]: ...


class CandidateRanker(Protocol):
    """Orders gated candidates. Deterministic by construction."""

    def rank(self, candidates: list[LibraryCandidate]) -> list[LibraryCandidate]: ...


class CandidateRetrievalPipeline:
    def __init__(
        self,
        ecosystem: Ecosystem,
        *,
        osv: OSVService,
        gate: CandidateGate,
        features: FeatureCollector,
        ranker: CandidateRanker,
    ):
        self._ecosystem = ecosystem
        self._osv = osv
        self._gate = gate
        self._features = features
        self._ranker = ranker

    def version_candidates(self, source: PackageRef) -> list[LibraryCandidate]:
        """Clean releases of the same library, straight from advisory ranges."""
        return [
            LibraryCandidate(
                ref=PackageRef(self._ecosystem.name, source.name, version),
                kind="version",
                sources=["osv"],
                relation_label=RelationLabel.VERSION_UPGRADE,
            )
            for version in self._osv.fixed_versions_after(source)
        ]

    def substitution_candidates(
        self,
        source: PackageRef,
        web_candidates: list[WebCandidate],
    ) -> list[LibraryCandidate]:
        candidates = []
        for found in web_candidates:
            if found.name == source.name:
                continue
            candidates.append(
                LibraryCandidate(
                    ref=PackageRef(self._ecosystem.name, found.name, found.version),
                    kind="substitution",
                    sources=["web"],
                    relation_label=found.relation_label,
                    evidence_ids=list(found.evidence_ids),
                )
            )
        return candidates

    def run(
        self,
        source: PackageRef,
        *,
        search_queries: SearchQueries,
        libraries_io_hits: list[LibrariesIoHit],
        capabilities: list[str] | None = None,
        codeql_rows: list[dict[str, str]] | None = None,
        top_k: int = 10,
        known_evidence_ids: set[str] | None = None,
        callbacks: list | None = None,
    ) -> LibraryCandidateList:
        web_candidates = discover_web_candidates(
            self._ecosystem,
            source.name,
            source.version or "",
            search_queries,
            libraries_io_hits,
            capabilities=capabilities,
            codeql_rows=codeql_rows,
            top_k=top_k,
            known_evidence_ids=known_evidence_ids,
            callbacks=callbacks,
        )

        candidates = self.version_candidates(source) + self.substitution_candidates(
            source, web_candidates
        )
        logger.info(
            "Generated %d candidates before gating for %s", len(candidates), source.name
        )

        gated = self._gate.apply(source, candidates)
        # Metrics are collected only for survivors: the gate answers "is this a
        # substitute at all", which no security number can decide.
        measured = self._features.annotate(source, gated)
        ranked = self._ranker.rank(measured)
        return LibraryCandidateList(candidates=ranked[:top_k])
