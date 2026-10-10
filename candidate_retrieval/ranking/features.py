"""Compute the security and health columns for each candidate.

Columns are deliberately kept apart rather than folded into one number here: the
evaluation reports per-column deltas against the source library. Open advisories
are not a column; `ranking.advisories` turns them into hard drops and warnings.
"""

from __future__ import annotations

import logging
from typing import Protocol

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.models import CandidateFeatures, LibraryCandidate

logger = logging.getLogger(__name__)


class DependencySource(Protocol):
    def dependency_names(self, ref: PackageRef) -> set[str]: ...


class ScorecardSource(Protocol):
    def checks(self, ref: PackageRef) -> dict[str, float]: ...


class FeatureCollector:
    def __init__(
        self,
        ecosystem: Ecosystem,
        *,
        deps_dev: DependencySource,
        scorecard: ScorecardSource,
    ):
        self._ecosystem = ecosystem
        self._deps_dev = deps_dev
        self._scorecard = scorecard

    def features_for(
        self,
        ref: PackageRef,
        *,
        source_dependencies: set[str] | None = None,
    ) -> CandidateFeatures:
        if ref.version is None:
            logger.info("No version pinned for %s; metrics stay unknown", ref.name)
            return CandidateFeatures()

        dependencies = self._safe(lambda: self._deps_dev.dependency_names(ref), None)
        added = (
            len(dependencies - source_dependencies)
            if dependencies is not None and source_dependencies is not None
            else None
        )
        checks = self._safe(lambda: self._scorecard.checks(ref), {})
        return CandidateFeatures(
            added_dependencies=added,
            scorecard_maintained=checks.get("maintained"),
            scorecard_code_review=checks.get("code_review"),
            scorecard_security_policy=checks.get("security_policy"),
        )

    def annotate(
        self,
        source: PackageRef,
        candidates: list[LibraryCandidate],
    ) -> list[LibraryCandidate]:
        source_dependencies = self._safe(lambda: self._deps_dev.dependency_names(source), None)
        return [
            candidate.model_copy(
                update={
                    "features": self.features_for(
                        candidate.ref, source_dependencies=source_dependencies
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
