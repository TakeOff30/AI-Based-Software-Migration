"""Deterministic ordering of gated candidates by security risk.

No model participates. Each column is min-max normalised across the candidate set,
flipped where a larger value means safer, and combined with the configured weights;
lower is safer. Columns are never collapsed before this point, so the per-column
deltas stay available for reporting.
"""

from __future__ import annotations

import logging

from candidate_retrieval.models import CandidateFeatures, LibraryCandidate
from candidate_retrieval.ranking.config import RankingConfig, load_ranking_config

logger = logging.getLogger(__name__)

#: A column the data does not provide is neither evidence of risk nor of safety.
NEUTRAL_RISK = 0.5


def _column(features: CandidateFeatures, name: str) -> float | None:
    value = getattr(features, name, None)
    return None if value is None else float(value)


class SecurityScorer:
    def __init__(self, config: RankingConfig | None = None):
        self._config = config or load_ranking_config()

    @property
    def config(self) -> RankingConfig:
        return self._config

    def score_all(self, candidates: list[LibraryCandidate]) -> dict[tuple, float]:
        """Risk score per candidate key; normalisation is relative to this set."""
        bounds = {
            name: self._bounds(candidates, name) for name in self._config.weights
        }

        scores: dict[tuple, float] = {}
        for candidate in candidates:
            total = 0.0
            for name, spec in self._config.weights.items():
                risk = self._normalised_risk(candidate.features, name, bounds[name], spec)
                total += spec.weight * risk
            scores[candidate.key] = round(total, 6)
        return scores

    def _bounds(self, candidates: list[LibraryCandidate], name: str) -> tuple[float, float]:
        values = [
            value
            for value in (_column(candidate.features, name) for candidate in candidates)
            if value is not None
        ]
        return (min(values), max(values)) if values else (0.0, 0.0)

    def _normalised_risk(self, features, name, bounds, spec) -> float:
        value = _column(features, name)
        if value is None:
            return NEUTRAL_RISK

        low, high = bounds
        normalised = NEUTRAL_RISK if high == low else (value - low) / (high - low)
        return 1.0 - normalised if spec.higher_is_safer else normalised

    def rank(self, candidates: list[LibraryCandidate]) -> list[LibraryCandidate]:
        """Safest first. Ties break on coverage, then prior support, then name."""
        scores = self.score_all(candidates)
        scored = [
            candidate.model_copy(update={"security_score": scores[candidate.key]})
            for candidate in candidates
        ]
        return sorted(
            scored,
            key=lambda candidate: (
                candidate.security_score,
                -candidate.gate.api_coverage,
                -candidate.gate.prior_support,
                candidate.ref.name,
                candidate.ref.version or "",
            ),
        )
