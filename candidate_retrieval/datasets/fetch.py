"""Fetch the published migration datasets and fuse them into one prior.

Run once per machine. Each source repository is cloned shallowly and its commit
SHA recorded, so the prior a run used can be rebuilt byte-for-byte later.

**Licence.** MigrationHelper's ground truth is GPL-3.0, so a prior built from it is
GPL-derived and must not be redistributed under a different licence. `--mit-only`
omits it and yields a prior derived solely from MIT sources, at the cost of the
Maven rules. The fused output is git-ignored either way.
"""

import argparse
import json
import logging
import subprocess
import sys
from pathlib import Path

from candidate_retrieval.datasets.fused_pairs import FusedPairIndex
from candidate_retrieval.datasets.sources import (
    load_migration_helper,
    load_pymigbench,
    load_salm,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

DEFAULT_DATA_DIR = Path("./data/priors")
PRIOR_FILENAME = "comigration_prior.json"

SOURCES = {
    "salmc": {
        "url": "https://github.com/guhaiqiao/SALMC.git",
        "licence": "MIT",
        "gpl": False,
    },
    "pymigbench": {
        "url": "https://github.com/ualberta-smr/PyMigBench.git",
        "licence": "MIT",
        "gpl": False,
    },
    "migrationhelper": {
        "url": "https://github.com/hehao98/MigrationHelper.git",
        "licence": "GPL-3.0",
        "gpl": True,
    },
}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the co-migration prior.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument(
        "--mit-only",
        action="store_true",
        help="Skip GPL-3.0 sources (drops MigrationHelper's Maven rules).",
    )
    parser.add_argument(
        "--include-unconfirmed",
        action="store_true",
        help="Keep MigrationHelper rules its authors did not manually confirm.",
    )
    parser.add_argument(
        "--skip-clone",
        action="store_true",
        help="Use repositories already present under --data-dir.",
    )
    return parser.parse_args()


def _clone(name: str, url: str, target: Path) -> None:
    if target.exists():
        logger.info("%s already present at %s", name, target)
        return
    logger.info("Cloning %s", url)
    subprocess.run(
        ["git", "clone", "--depth", "1", url, str(target)],
        check=True,
        capture_output=True,
        text=True,
    )


def _head_sha(repo: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()
    except subprocess.CalledProcessError:
        return None


def main() -> int:
    args = _parse_args()
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    wanted = {
        name: spec
        for name, spec in SOURCES.items()
        if not (args.mit_only and spec["gpl"])
    }

    shas: dict[str, str] = {}
    for name, spec in wanted.items():
        target = data_dir / name
        if not args.skip_clone:
            _clone(name, spec["url"], target)
        sha = _head_sha(target)
        if sha:
            shas[name] = sha

    observations = []
    if "salmc" in wanted:
        for ecosystem in ("pypi", "maven"):
            observations.extend(load_salm(data_dir / "salmc", ecosystem))
    if "pymigbench" in wanted:
        observations.extend(load_pymigbench(data_dir / "pymigbench"))
    if "migrationhelper" in wanted:
        observations.extend(
            load_migration_helper(
                data_dir / "migrationhelper",
                confirmed_only=not args.include_unconfirmed,
            )
        )

    index = FusedPairIndex.from_observations(observations)
    path = index.save(data_dir / PRIOR_FILENAME, provenance_shas=shas)

    licences = sorted({spec["licence"] for spec in wanted.values()})
    logger.info("Prior licences: %s", ", ".join(licences))
    print(json.dumps({"prior": str(path), "licences": licences, **index.stats()}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
