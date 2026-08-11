import argparse
import json
import logging
import sys

from dotenv import load_dotenv

load_dotenv()

from candidate_retrieval.codeql_analysis import run_codeql_analysis
from candidate_retrieval.graph.keyword_extractor import extract_keywords
from candidate_retrieval.run import mixed_sources_to_candidates, run_web_search_orchestrator
from candidate_retrieval.services.libraries_io import search_libraries

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

MOCK_CODEQL_ROWS = [
    {
        "memberName": "read_csv",
        "col2": "The codebase calls the 'read_csv' method from pandas.",
    },
    {
        "memberName": "DataFrame",
        "col2": "The codebase calls the 'DataFrame' method from pandas.",
    },
]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analogical library retriever.")
    parser.add_argument("target_repo", help="Target repository path.")
    parser.add_argument("library_name", help="Dependency name (e.g. pandas).")
    parser.add_argument(
        "library_version",
        help="Version currently in use (e.g. 1.5.3).",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=10,
        help="Maximum number of candidate libraries to return.",
    )
    parser.add_argument(
        "--skip-codeql",
        action="store_true",
        help="Skip CodeQL; use empty usage rows (combine with --mock-queries).",
    )
    parser.add_argument(
        "--mock-queries",
        action="store_true",
        help="Use mock CodeQL usage rows for development without CodeQL CLI.",
    )
    return parser.parse_args()


def _load_codeql_rows(args: argparse.Namespace) -> list[dict[str, str]]:
    if args.mock_queries:
        logger.info("Using mock CodeQL rows")
        return list(MOCK_CODEQL_ROWS)

    if args.skip_codeql:
        logger.info("Skipping CodeQL analysis")
        return []

    logger.info(
        "Starting CodeQL analysis repo=%s library=%s",
        args.target_repo,
        args.library_name,
    )
    return run_codeql_analysis(args.target_repo, args.library_name)


def main() -> int:
    args = _parse_args()
    codeql_rows = _load_codeql_rows(args)
    logger.info("CodeQL phase complete: %d usage rows", len(codeql_rows))

    semantic, search_queries = extract_keywords(
        codeql_rows,
        args.library_name,
        args.library_version,
        k_queries=6,
    )

    libraries_io_hits = search_libraries(semantic.keywords, platform="pypi")

    orchestrator_result, web_findings = run_web_search_orchestrator(
        args.library_name,
        args.library_version,
        search_queries,
        libraries_io_hits,
        capabilities=semantic.capabilities,
        codeql_rows=codeql_rows,
        top_k=args.top_k,
    )
    if orchestrator_result is None:
        logger.warning("Using mixed Libraries.io + web candidate fallback")
        candidates = mixed_sources_to_candidates(
            libraries_io_hits,
            web_findings,
            top_k=args.top_k,
        )
    else:
        candidates = orchestrator_result

    output = {
        "source_library": args.library_name,
        "source_version": args.library_version,
        "codeql_rows": codeql_rows,
        "keywords": semantic.model_dump(),
        "search_queries": search_queries.model_dump(),
        "libraries_io_hits": [h.model_dump() for h in libraries_io_hits],
        "web_findings": [f.model_dump() for f in web_findings],
        "candidates": candidates.model_dump(),
        "top_k": args.top_k,
    }
    logger.info(
        "Pipeline complete: %d candidates for library=%s",
        len(candidates.candidates),
        args.library_name,
    )
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
