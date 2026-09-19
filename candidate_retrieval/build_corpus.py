"""Freeze a searchable corpus so later runs are reproducible.

Three kinds of page go in, following BrowseComp-Plus. **Anchored** pages are pulled
per library in the task set, which guarantees every gold target is reachable — so a
miss is the agent's failure, not the corpus's. **Negative** pages come from
decomposed queries and make retrieval non-trivial. **Rollout** pages are pooled by
running the pipeline itself in `record` mode, and are appended by that run rather
than here.
"""

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from candidate_retrieval.datasets import FusedPairIndex
from candidate_retrieval.datasets.fetch import DEFAULT_DATA_DIR, PRIOR_FILENAME
from candidate_retrieval.ecosystems import ECOSYSTEM_NAMES, for_name
from candidate_retrieval.snapshot.corpus import (
    DEFAULT_RESULTS_PER_QUERY,
    CorpusBuilder,
    CorpusWriter,
)
from tools.knowledge import _fetch_url_content
from utils.log_redaction import install_secret_redaction
from tools.search_backend import LiveDDGSBackend

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Registries that only accept a key as a query parameter would otherwise
# have it logged verbatim by the HTTP client.
install_secret_redaction()

#: Angles that surface a library's own pages and the comparisons naming its rivals.
ANCHOR_TEMPLATES = (
    "{library}",
    "{library} documentation",
    "{library} alternatives",
    "{library} vs",
    "{library} migration guide",
    "{library} security advisory",
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a frozen search corpus.")
    parser.add_argument("ecosystem", choices=ECOSYSTEM_NAMES)
    parser.add_argument(
        "libraries",
        type=Path,
        nargs="?",
        help="Text file with one package name per line (sources, targets, distractors).",
    )
    parser.add_argument(
        "--from-prior",
        action="store_true",
        help="Anchor on every library the co-migration prior mentions, so each known "
        "migration target has pages in the corpus and a miss is the agent's failure.",
    )
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--snapshot-id", default=date.today().isoformat())
    parser.add_argument("--snapshot-dir", type=Path, default=Path("./snapshots"))
    parser.add_argument(
        "--results-per-query",
        type=int,
        default=DEFAULT_RESULTS_PER_QUERY,
        help="Hits kept per angle.",
    )
    return parser.parse_args()


def _library_names(args: argparse.Namespace, ecosystem_name: str) -> list[str]:
    names: set[str] = set()

    if args.from_prior:
        prior_path = Path(args.data_dir) / PRIOR_FILENAME
        if not prior_path.exists():
            raise SystemExit(
                f"--from-prior needs {prior_path}; build it with candidate_retrieval.datasets.fetch"
            )
        names |= FusedPairIndex.load(prior_path).libraries(ecosystem_name)

    if args.libraries:
        names |= {
            line.strip()
            for line in args.libraries.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        }

    if not names:
        raise SystemExit("Give a libraries file, --from-prior, or both")
    return sorted(names)


def main() -> int:
    args = _parse_args()
    ecosystem = for_name(args.ecosystem)
    libraries = _library_names(args, ecosystem.name)

    target = Path(args.snapshot_dir) / "corpus" / args.snapshot_id / ecosystem.name
    writer = CorpusWriter(target, snapshot_id=args.snapshot_id, ecosystem=ecosystem.name)
    builder = CorpusBuilder(
        writer,
        search_backend=LiveDDGSBackend(),
        fetch_page=_fetch_url_content,
        results_per_query=args.results_per_query,
    )

    for index, library in enumerate(libraries, start=1):
        logger.info("Anchoring %s (%d/%d)", library, index, len(libraries))
        for template in ANCHOR_TEMPLATES:
            query = template.format(library=library)
            origin = "anchored" if template == "{library}" else "negative"
            builder.harvest(query, origin=origin, anchor_lib=library)

    directory = writer.close()
    logger.info("Corpus frozen at %s", directory)
    print(directory)
    return 0


if __name__ == "__main__":
    sys.exit(main())
