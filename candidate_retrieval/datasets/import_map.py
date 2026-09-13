"""PyPI distribution name -> importable module root, at ecosystem scale.

`utils.code_retrieval.IMPORT_NAME_OVERRIDES` hand-lists thirteen packages. Every
other divergence between a distribution name and its import root makes the CodeQL
query match nothing and the pipeline report zero usage *without an error*. SALM's
replication package ships a mined map covering ~10k distributions, which closes
most of that gap.
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

SALM_IMPORT_MAP = Path("migration") / "p2i_simple.csv"


def _normalise(name: str) -> str:
    return name.strip().lower().replace("_", "-").replace(".", "-")


def _preference(package: str, import_name: str) -> tuple:
    """Rank candidate import roots for one distribution.

    A root matching the distribution name wins; otherwise prefer the shortest, then
    alphabetical order, so the choice never depends on file ordering. This filters
    out build artefacts such as the `_cffi__x...` roots the mining picked up.
    """
    matches_package = _normalise(import_name) != _normalise(package)
    return (matches_package, len(import_name), import_name)


def load_package_to_import(path: Path | str) -> dict[str, str]:
    """`{canonical distribution: import root}` from SALM's `p2i_simple.csv`."""
    source = Path(path)
    if not source.exists():
        logger.warning("Import map missing: %s", source)
        return {}

    candidates: dict[str, list[str]] = {}
    with source.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            package = (row.get("package") or "").strip()
            import_name = (row.get("import") or "").strip()
            if not package or not import_name:
                continue
            candidates.setdefault(_normalise(package), []).append(import_name)

    mapping = {
        package: min(names, key=lambda name: _preference(package, name))
        for package, names in candidates.items()
    }
    logger.info("Loaded %d package->import entries from %s", len(mapping), source)
    return mapping
