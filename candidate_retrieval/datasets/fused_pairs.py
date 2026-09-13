"""One co-migration prior fused from several published datasets.

Migrations that people actually performed are strong evidence that two libraries
substitute for each other — the signal every mining-based recommender is built on
(Teyton et al. 2012; He et al. 2021). It is used here only as a *gate feature and a
tie-break*, never as a candidate source: a pair with no recorded history is exactly
the cold-start case the web-search agents exist to cover, and it must not be
penalised for being absent here.

Support is directional. `requests -> httpx` being common says nothing about the
reverse, and SALM's directionality analysis found migrations are largely one-way.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)

PairKey = tuple[str, str, str]


@dataclass(frozen=True)
class PairObservation:
    """One recorded migration from `source` to `target`."""

    ecosystem: str
    source: str
    target: str
    provenance: str
    observed_at: str | None = None


@dataclass
class PairRecord:
    support: int = 0
    provenance: set[str] = field(default_factory=set)
    first_seen: str | None = None
    last_seen: str | None = None

    def observe(self, observation: PairObservation) -> None:
        self.support += 1
        self.provenance.add(observation.provenance)
        if observation.observed_at:
            if self.first_seen is None or observation.observed_at < self.first_seen:
                self.first_seen = observation.observed_at
            if self.last_seen is None or observation.observed_at > self.last_seen:
                self.last_seen = observation.observed_at


class FusedPairIndex:
    """Implements the `PriorIndex` protocol the analogical gate consumes."""

    def __init__(self, observations: Iterable[PairObservation] | None = None):
        self._observations: list[PairObservation] = list(observations or [])
        self._records: dict[PairKey, PairRecord] = {}
        for observation in self._observations:
            key = (observation.ecosystem, observation.source, observation.target)
            self._records.setdefault(key, PairRecord()).observe(observation)

    @classmethod
    def from_observations(cls, observations: Iterable[PairObservation]) -> "FusedPairIndex":
        return cls(observations)

    def support(self, ecosystem: str, source: str, target: str) -> int:
        record = self._records.get((ecosystem, source, target))
        return record.support if record else 0

    def provenance(self, ecosystem: str, source: str, target: str) -> list[str]:
        record = self._records.get((ecosystem, source, target))
        return sorted(record.provenance) if record else []

    def targets(self, ecosystem: str, source: str) -> dict[str, int]:
        """Known migration targets for `source`, most-supported first."""
        matches = {
            key[2]: record.support
            for key, record in self._records.items()
            if key[0] == ecosystem and key[1] == source
        }
        return dict(sorted(matches.items(), key=lambda pair: (-pair[1], pair[0])))

    def sources(self, ecosystem: str) -> set[str]:
        return {key[1] for key in self._records if key[0] == ecosystem}

    def targets_in(self, ecosystem: str) -> set[str]:
        return {key[2] for key in self._records if key[0] == ecosystem}

    def libraries(self, ecosystem: str) -> set[str]:
        """Every library the prior mentions — the anchor set for corpus building."""
        return self.sources(ecosystem) | self.targets_in(ecosystem)

    def holdout(self, pairs: Iterable[PairKey]) -> "FusedPairIndex":
        """Drop the named pairs, making them cold-start for evaluation."""
        excluded = set(pairs)
        return FusedPairIndex(
            observation
            for observation in self._observations
            if (observation.ecosystem, observation.source, observation.target) not in excluded
        )

    def without_provenance(self, provenances: set[str]) -> "FusedPairIndex":
        """Drop whole datasets — for a licence-restricted or ablated prior."""
        return FusedPairIndex(
            observation
            for observation in self._observations
            if observation.provenance not in provenances
        )

    def before(self, timestamp: str) -> "FusedPairIndex":
        """Temporal split. Undated observations are kept: dropping them would bias
        the prior against whole datasets rather than against later migrations."""
        return FusedPairIndex(
            observation
            for observation in self._observations
            if observation.observed_at is None or observation.observed_at < timestamp
        )

    def stats(self) -> dict:
        by_ecosystem = Counter(key[0] for key in self._records)
        by_provenance = Counter(
            observation.provenance for observation in self._observations
        )
        return {
            "pairs": len(self._records),
            "observations": len(self._observations),
            "pairs_by_ecosystem": dict(sorted(by_ecosystem.items())),
            "observations_by_provenance": dict(sorted(by_provenance.items())),
        }

    def save(self, path: Path | str, *, provenance_shas: dict[str, str] | None = None) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "provenance_shas": provenance_shas or {},
                    "stats": self.stats(),
                    "observations": [
                        {
                            "ecosystem": observation.ecosystem,
                            "source": observation.source,
                            "target": observation.target,
                            "provenance": observation.provenance,
                            "observed_at": observation.observed_at,
                        }
                        for observation in self._observations
                    ],
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        logger.info("Wrote co-migration prior to %s (%s)", target, self.stats())
        return target

    @classmethod
    def load(cls, path: Path | str) -> "FusedPairIndex":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            PairObservation(**observation) for observation in payload["observations"]
        )
