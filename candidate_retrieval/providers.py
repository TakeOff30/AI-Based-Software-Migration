"""Candidate providers: each turns one data source into candidates plus the evidence they cite.

The default providers read data records only (OSV ranges, the co-migration prior,
Libraries.io), so their output is reproducible from the snapshot store.
`LlmWebProvider` is the LLM discovery path, built only on `--llm-discovery`; its
modules are imported inside it so a default run never loads them.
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
    SemanticKeywords,
)
from candidate_retrieval.services.libraries_io import LibrariesIoService, search_libraries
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


class LlmWebProvider:
    """LLM discovery: keyword extraction, a Libraries.io search on those keywords, Deep Agents.

    Disabled by default; see the module README for why.
    """

    def __init__(
        self,
        ecosystem: Ecosystem,
        *,
        codeql_rows: list[dict[str, str]],
        top_k: int,
        known_evidence_ids: set[str] | None,
        callbacks: list,
    ):
        self._ecosystem = ecosystem
        self._codeql_rows = codeql_rows
        self._top_k = top_k
        self._known_evidence_ids = known_evidence_ids
        self._callbacks = callbacks
        self.semantic: SemanticKeywords | None = None

    def candidates(self, source: PackageRef) -> LibraryCandidateList:
        from candidate_retrieval.graph.keyword_extractor import extract_keywords
        from candidate_retrieval.run import discover_web_candidates

        version = source.version or ""
        self.semantic, search_queries = extract_keywords(
            self._codeql_rows, source.name, version, k_queries=6
        )
        libraries_io_hits = search_libraries(
            self.semantic.keywords, platform=self._ecosystem.libraries_io_platform
        )
        web_candidates = discover_web_candidates(
            self._ecosystem,
            source.name,
            version,
            search_queries,
            libraries_io_hits,
            capabilities=self.semantic.capabilities,
            codeql_rows=self._codeql_rows,
            top_k=self._top_k,
            known_evidence_ids=self._known_evidence_ids,
            callbacks=self._callbacks,
        )
        return LibraryCandidateList(
            candidates=[
                LibraryCandidate(
                    ref=PackageRef(self._ecosystem.name, found.name, found.version),
                    kind="substitution",
                    sources=["web"],
                    relation_label=found.relation_label,
                    evidence_ids=list(found.evidence_ids),
                )
                for found in web_candidates
                if found.name != source.name
            ]
        )
