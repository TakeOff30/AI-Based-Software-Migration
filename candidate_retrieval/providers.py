"""Candidate providers: each turns one data source into candidates plus the evidence they cite.

The providers read data records only (OSV ranges, the co-migration prior,
Libraries.io), so their output is reproducible from the snapshot store.
"""

from __future__ import annotations

import logging

from candidate_retrieval.datasets.fetch import SOURCES as PRIOR_DATASETS
from candidate_retrieval.datasets.fused_pairs import FusedPairIndex
from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.models import (
    Evidence,
    LibraryCandidate,
    LibraryCandidateList,
    RelationLabel,
)
from candidate_retrieval.services.libraries_io import LibrariesIoService
from candidate_retrieval.services.osv import OSVService
from candidate_retrieval.services.registry import RegistryService

logger = logging.getLogger(__name__)


class OsvVersionProvider:
    """Clean releases of the same library, straight from advisory ranges.

    An OSV `fixed` boundary is not always a release you can install: django removed
    1.11.19 from PyPI, and 1.7c3 is a release candidate. Only boundaries the registry
    lists as published final releases are proposed.
    """

    def __init__(self, ecosystem: Ecosystem, osv: OSVService, releases: RegistryService):
        self._ecosystem = ecosystem
        self._osv = osv
        self._releases = releases

    def candidates(self, source: PackageRef) -> LibraryCandidateList:
        published = self._releases.stable_versions(source.name)
        return LibraryCandidateList(
            candidates=[
                LibraryCandidate(
                    ref=PackageRef(self._ecosystem.name, source.name, version),
                    kind="version",
                    sources=["osv"],
                    relation_label=RelationLabel.VERSION_UPGRADE,
                )
                for version in self._osv.fixed_versions_after(source)
                if version in published
            ]
        )


def _dataset_url(provenance: str) -> str:
    # The prior names SALM observations "salm"; its source entry is the SALMC repository.
    dataset = "salmc" if provenance == "salm" else provenance
    return PRIOR_DATASETS[dataset]["url"].removesuffix(".git")


class PriorProvider:
    """Targets developers actually migrated `source` to, cited by the datasets that recorded it."""

    def __init__(self, ecosystem: Ecosystem, prior: FusedPairIndex):
        self._ecosystem = ecosystem
        self._prior = prior

    def candidates(self, source: PackageRef) -> LibraryCandidateList:
        ecosystem = self._ecosystem.name
        candidates: list[LibraryCandidate] = []
        evidence: list[Evidence] = []
        for target, support in self._prior.targets(ecosystem, source.name).items():
            provenances = self._prior.provenance(ecosystem, source.name, target)
            cited = [
                Evidence(
                    id=f"prior:{provenance}:{source.name}->{target}",
                    url=_dataset_url(provenance),
                    title=f"{source.name} -> {target}",
                    snippet=f"{support} recorded migrations ({', '.join(provenances)})",
                )
                for provenance in provenances
            ]
            evidence.extend(cited)
            candidates.append(
                LibraryCandidate(
                    ref=PackageRef(ecosystem, target),
                    kind="substitution",
                    sources=["prior"],
                    relation_label=RelationLabel.MODERN_REPLACEMENT,
                    evidence_ids=[item.id for item in cited],
                )
            )
        return LibraryCandidateList(candidates=candidates, evidence=evidence)


class LibrariesIoProvider:
    """Projects sharing a keyword with the source's own Libraries.io entry.

    A package named under several keywords appears once per keyword; the pipeline's
    merge folds those into one candidate citing every keyword.
    """

    def __init__(self, ecosystem: Ecosystem, libraries_io: LibrariesIoService):
        self._ecosystem = ecosystem
        self._libraries_io = libraries_io

    def candidates(self, source: PackageRef) -> LibraryCandidateList:
        try:
            keywords = self._libraries_io.keywords(source.name)
        except Exception as exc:
            logger.error("Libraries.io project lookup failed for %s: %s", source.name, exc)
            return LibraryCandidateList()
        if not keywords:
            logger.info("Libraries.io lists no keywords for %s; skipping search", source.name)
            return LibraryCandidateList()

        candidates: list[LibraryCandidate] = []
        evidence: list[Evidence] = []
        for keyword in keywords:
            try:
                hits = self._libraries_io.search(keyword)
            except Exception as exc:
                logger.error("Libraries.io search failed for keyword=%r: %s", keyword, exc)
                continue
            for hit in hits:
                try:
                    name = self._ecosystem.canonical(hit.name)
                except ValueError:
                    continue
                if name == source.name:
                    continue
                item = Evidence(
                    id=f"libraries_io:{keyword}:{name}",
                    url=hit.source_url
                    or f"https://libraries.io/{self._ecosystem.libraries_io_platform}/{hit.name}",
                    title=hit.name,
                    snippet=f"rank {hit.rank} for keyword {keyword!r}",
                )
                evidence.append(item)
                candidates.append(
                    LibraryCandidate(
                        ref=PackageRef(self._ecosystem.name, name),
                        kind="substitution",
                        sources=["libraries_io"],
                        relation_label=RelationLabel.COMPETITOR,
                        evidence_ids=[item.id],
                    )
                )
        logger.info(
            "Libraries.io: %d hits for %d keywords of %s", len(candidates), len(keywords), source.name
        )
        return LibraryCandidateList(candidates=candidates, evidence=evidence)
