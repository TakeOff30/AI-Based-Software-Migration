"""Loaders for the published migration datasets that form the prior.

| Dataset | Ecosystems | Licence | What it contributes |
|---------|-----------|---------|---------------------|
| SALM (Gu, He, Zhou; SANER 2023) | PyPI, Maven | MIT | 7,642 Python and 20,099 Java self-admitted migration commits |
| PyMigBench 2.0 (Islam et al.; MSR 2023 / FSE 2024) | PyPI | MIT | 321 curated, manually validated migrations |
| MigrationHelper GT (He et al.; SANER 2021) | Maven | **GPL-3.0** | 4,376 mined rules, 787 manually confirmed |

MigrationHelper's licence is copyleft, so anything derived from it inherits that.
`fetch.py` can build the prior without it; the resulting index is MIT-only.
"""

from __future__ import annotations

import csv
import logging
import sys
from pathlib import Path
from typing import Iterator

import yaml

from candidate_retrieval.datasets.fused_pairs import PairObservation
from candidate_retrieval.ecosystems import for_name

logger = logging.getLogger(__name__)

#: SALM names its files by language; we address ecosystems by package registry.
_SALM_LANGUAGE = {"pypi": "python", "maven": "java"}

#: Commit messages are embedded whole, and some exceed the default field limit.
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


def _canonical(ecosystem_name: str, raw: str) -> str | None:
    try:
        return for_name(ecosystem_name).canonical(raw)
    except ValueError:
        return None


def load_salm(root: Path | str, ecosystem_name: str) -> Iterator[PairObservation]:
    """One observation per migration commit. Direction is `rem_lib` -> `add_lib`."""
    language = _SALM_LANGUAGE[ecosystem_name]
    path = Path(root) / "migration" / f"{language}_migration.csv"
    if not path.exists():
        logger.warning("SALM file missing: %s", path)
        return

    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            source = _canonical(ecosystem_name, row.get("rem_lib") or "")
            target = _canonical(ecosystem_name, row.get("add_lib") or "")
            if not source or not target or source == target:
                continue
            yield PairObservation(
                ecosystem=ecosystem_name,
                source=source,
                target=target,
                provenance="salm",
                observed_at=(row.get("time_stamp") or "").strip() or None,
            )


def load_pymigbench(root: Path | str) -> Iterator[PairObservation]:
    """One observation per curated migration. PyPI only."""
    directory = Path(root) / "data" / "migration"
    if not directory.is_dir():
        logger.warning("PyMigBench directory missing: %s", directory)
        return

    for path in sorted(directory.glob("*.yaml")):
        try:
            record = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            logger.warning("Skipping unreadable %s: %s", path.name, exc)
            continue

        source = _canonical("pypi", str(record.get("source") or ""))
        target = _canonical("pypi", str(record.get("target") or ""))
        if not source or not target or source == target:
            continue
        yield PairObservation(
            ecosystem="pypi",
            source=source,
            target=target,
            provenance="pymigbench",
            observed_at=None,
        )


def load_migration_helper(
    root: Path | str,
    *,
    confirmed_only: bool = True,
) -> Iterator[PairObservation]:
    """Maven rules. `ruleCount` becomes that many observations, so a rule mined from
    many projects outweighs one seen once — the support signal He et al. rank on."""
    path = Path(root) / "evaluation" / "ground-truth.csv"
    if not path.exists():
        logger.warning("MigrationHelper ground truth missing: %s", path)
        return

    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if confirmed_only and (row.get("isConfirmed") or "").upper() != "TRUE":
                continue

            source = _canonical("maven", row.get("fromLib") or "")
            target = _canonical("maven", row.get("toLib") or "")
            if not source or not target or source == target:
                continue

            try:
                repetitions = max(1, int(row.get("ruleCount") or 1))
            except ValueError:
                repetitions = 1

            for _ in range(repetitions):
                yield PairObservation(
                    ecosystem="maven",
                    source=source,
                    target=target,
                    provenance="migrationhelper",
                    observed_at=None,
                )
