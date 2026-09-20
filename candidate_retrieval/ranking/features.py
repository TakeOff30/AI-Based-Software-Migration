"""Compute the security and health columns for each candidate.

Columns are deliberately kept apart rather than folded into one number here: the
evaluation reports per-column deltas against the source library, and introduced
vulnerabilities must never be netted against eliminated ones.
"""

from __future__ import annotations

import logging

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.models import CandidateFeatures, LibraryCandidate
from candidate_retrieval.services.deps_dev import DepsDevService
from candidate_retrieval.services.exploitability import ExploitabilityService
from candidate_retrieval.services.osv import OSVService

logger = logging.getLogger(__name__)


class FeatureCollector:
    def __init__(
        self,
        ecosystem: Ecosystem,
        *,
        osv: OSVService,
        deps_dev: DepsDevService,
        exploitability: ExploitabilityService,
    ):
        self._ecosystem = ecosystem
        self._osv = osv
        self._deps_dev = deps_dev
        self._exploitability = exploitability

    def features_for(
        self,
        ref: PackageRef,
        *,
        source_dependencies: set[str] | None = None,
        kev_ids: set[str] | None = None,
    ) -> CandidateFeatures:
        if ref.version is None:
            logger.info("No version pinned for %s; metrics stay at their defaults", ref.name)
            return CandidateFeatures()

        advisories = self._safe(lambda: self._osv.open_vulns(ref), [])
        kev = kev_ids if kev_ids is not None else self._safe(self._exploitability.kev_ids, set())

        vd_cvss = sum(advisory.cvss_score or 0.0 for advisory in advisories)
        epss_exposure = 0.0
        kev_hits = 0
        for advisory in advisories:
            for cve_id in advisory.cve_ids:
                epss_exposure += self._safe(lambda: self._exploitability.epss(cve_id), 0.0)
                if cve_id in kev:
                    kev_hits += 1

        dependencies = self._safe(lambda: self._deps_dev.dependency_names(ref), set())
        scorecard = self._safe(lambda: self._deps_dev.scorecard(ref), {})

        return CandidateFeatures(
            vd_cvss=round(vd_cvss, 4),
            epss_exposure=round(epss_exposure, 6),
            kev_hits=kev_hits,
            open_vuln_count=len(advisories),
            transitive_count=len(dependencies),
            scorecard_overall=scorecard.get("overall"),
            scorecard_maintained=scorecard.get("maintained"),
            shared_transitives_with_source=len(dependencies & (source_dependencies or set())),
            dependents=self._safe(lambda: self._deps_dev.dependents(ref), 0),
        )

    def annotate(
        self,
        source: PackageRef,
        candidates: list[LibraryCandidate],
    ) -> list[LibraryCandidate]:
        source_dependencies = self._safe(
            lambda: self._deps_dev.dependency_names(source), set()
        )
        kev_ids = self._safe(self._exploitability.kev_ids, set())

        return [
            candidate.model_copy(
                update={
                    "features": self.features_for(
                        candidate.ref,
                        source_dependencies=source_dependencies,
                        kev_ids=kev_ids,
                    )
                }
            )
            for candidate in candidates
        ]

    @staticmethod
    def _safe(call, default):
        """One unavailable metric must not lose the whole candidate set."""
        try:
            return call()
        except Exception as exc:
            logger.warning("Metric lookup failed (%s); using default", exc)
            return default
