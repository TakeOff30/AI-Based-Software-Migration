"""Deterministic ordering of gated candidates: API fit first, then security risk.

No model participates. Candidates are grouped into coverage bands of 0.1, best fit
first, so a library that cannot replace the source never wins on security alone.
Inside a band, each column is min-max normalised across the candidate set (counts
marked `log_scale` as log(1 + n) first), flipped where a larger value means safer, and
combined with the configured weights; lower is safer. Columns are never collapsed before this point, so the per-column deltas stay
available for reporting.
"""

from __future__ import annotations

import logging
import math

from candidate_retrieval.models import CandidateFeatures, LibraryCandidate
from candidate_retrieval.ranking.config import FeatureWeight, RankingConfig, load_ranking_config

logger = logging.getLogger(__name__)

#: A column the data does not provide is neither evidence of risk nor of safety.
NEUTRAL_RISK = 0.5


def _column(features: CandidateFeatures, name: str, spec: FeatureWeight) -> float | None:
    value = getattr(features, name, None)
    if value is None:
        return None
    return math.log1p(value) if spec.log_scale else float(value)


def coverage_band(candidate: LibraryCandidate) -> int:
    """Coverage in tenths: 0.91 and 0.99 are the same fit, so security decides between them."""
    if candidate.kind == "version" and not candidate.gate.api_coverage_measured:
        # A release of the source library itself whose surface could not be extracted.
        return 10
    return math.floor(candidate.gate.api_coverage * 10)


class SecurityScorer:
    def __init__(self, config: RankingConfig | None = None):
        self._config = config or load_ranking_config()

    @property
    def config(self) -> RankingConfig:
        return self._config

    def score_all(self, candidates: list[LibraryCandidate]) -> dict[tuple, float]:
        """Risk score per candidate key; normalisation is relative to this set."""
        bounds = {
            name: self._bounds(candidates, name, spec) for name, spec in self._config.weights.items()
        }

        scores: dict[tuple, float] = {}
        for candidate in candidates:
            total = 0.0
            for name, spec in self._config.weights.items():
                risk = self._normalised_risk(candidate.features, name, bounds[name], spec)
                total += spec.weight * risk
            scores[candidate.key] = round(total, 6)
        return scores

    def _bounds(
        self, candidates: list[LibraryCandidate], name: str, spec: FeatureWeight
    ) -> tuple[float, float]:
        values = [
            value
            for value in (_column(candidate.features, name, spec) for candidate in candidates)
            if value is not None
        ]
        return (min(values), max(values)) if values else (0.0, 0.0)

    def _normalised_risk(self, features, name, bounds, spec) -> float:
        value = _column(features, name, spec)
        if value is None:
            return NEUTRAL_RISK

        low, high = bounds
        normalised = NEUTRAL_RISK if high == low else (value - low) / (high - low)
        return 1.0 - normalised if spec.higher_is_safer else normalised

    def rank(self, candidates: list[LibraryCandidate]) -> list[LibraryCandidate]:
        """Best coverage band first, safest first inside a band.

        Ties break on exact coverage, then prior support, then name.
        """
        scores = self.score_all(candidates)
        scored = [
            candidate.model_copy(update={"security_score": scores[candidate.key]})
            for candidate in candidates
        ]
        return sorted(
            scored,
            key=lambda candidate: (
                -coverage_band(candidate),
                candidate.security_score,
                -candidate.gate.api_coverage,
                -candidate.gate.prior_support,
                candidate.ref.name,
                candidate.ref.version or "",
            ),
        )
