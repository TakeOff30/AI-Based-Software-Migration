"""Ranking configuration, loaded from optional `[candidate_retrieval.ranking]`.

Weights are configuration, not code, because the ranking claim has to survive a
sensitivity analysis: reviewers will ask what happens to the top pick when the
weights move, and that question is only answerable if they are declared in one place.
"""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

logger = logging.getLogger(__name__)

_PIPELINE_TOML = Path(__file__).resolve().parent.parent.parent / "pipeline.toml"


@dataclass(frozen=True)
class FeatureWeight:
    weight: float
    #: True when a larger value means a *safer* candidate (Scorecard checks).
    higher_is_safer: bool = False
    #: Compare log(1 + value), for counts where one large value would flatten the rest.
    log_scale: bool = False


#: Risk columns and their relative importance. Kept separate from the score so a
#: reader can see what each number contributes. The Scorecard weights follow
#: Scorecard's own risk levels: Maintained and Code-Review are High (7.5),
#: Security-Policy is Medium (5).
DEFAULT_WEIGHTS: dict[str, FeatureWeight] = {
    "added_dependencies": FeatureWeight(1.5, log_scale=True),
    "scorecard_maintained": FeatureWeight(1.5, higher_is_safer=True),
    "scorecard_code_review": FeatureWeight(1.5, higher_is_safer=True),
    "scorecard_security_policy": FeatureWeight(1.0, higher_is_safer=True),
}


@dataclass(frozen=True)
class RankingConfig:
    min_coverage: float = 0.2
    weights: dict[str, FeatureWeight] = field(
        default_factory=lambda: dict(DEFAULT_WEIGHTS)
    )

    def weight_values(self) -> dict[str, float]:
        """Flat view for the run manifest."""
        return {name: spec.weight for name, spec in self.weights.items()}


def merge_ranking_config(section: dict | None) -> RankingConfig:
    base = RankingConfig()
    if not section:
        return base

    weights = dict(base.weights)
    for name, value in (section.get("weights") or {}).items():
        if name not in weights:
            logger.warning("Ignoring unknown ranking weight %r", name)
            continue
        try:
            weights[name] = replace(weights[name], weight=float(value))
        except (TypeError, ValueError):
            logger.warning("Ignoring non-numeric weight for %r: %r", name, value)

    min_coverage = base.min_coverage
    if "min_coverage" in section:
        try:
            min_coverage = float(section["min_coverage"])
        except (TypeError, ValueError):
            logger.warning("Ignoring non-numeric min_coverage: %r", section["min_coverage"])

    return RankingConfig(min_coverage=min_coverage, weights=weights)


def load_ranking_config() -> RankingConfig:
    if not _PIPELINE_TOML.exists():
        return RankingConfig()
    with _PIPELINE_TOML.open("rb") as handle:
        data = tomllib.load(handle)
    section = (data.get("candidate_retrieval") or {}).get("ranking")
    return merge_ranking_config(section if isinstance(section, dict) else None)
