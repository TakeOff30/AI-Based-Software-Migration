import json
import logging
import os

from pydantic import ValidationError

from candidate_retrieval.graph.agents import build_orchestrator
from candidate_retrieval.models import (
    LibrariesIoHit,
    LibraryCandidate,
    LibraryCandidateList,
    SearchQueries,
)

logger = logging.getLogger(__name__)


def libraries_io_to_candidates(
    hits: list[LibrariesIoHit],
    *,
    top_k: int,
) -> LibraryCandidateList:
    candidates: list[LibraryCandidate] = []
    for hit in hits[:top_k]:
        candidates.append(
            LibraryCandidate(
                name=hit.name,
                sources=["libraries_io"],
                rationale=(
                    f"Libraries.io match (platform={hit.platform}, rank={hit.rank})"
                ),
            )
        )
    return LibraryCandidateList(candidates=candidates)


def _parse_structured_response(result: dict) -> LibraryCandidateList | None:
    structured = result.get("structured_response")
    if structured is None:
        return None

    if isinstance(structured, LibraryCandidateList):
        return structured

    if isinstance(structured, dict):
        try:
            return LibraryCandidateList.model_validate(structured)
        except ValidationError:
            return None

    return None


def run_web_search_orchestrator(
    source_library: str,
    source_version: str,
    search_queries: SearchQueries,
    libraries_io_hits: list[LibrariesIoHit],
    *,
    top_k: int = 10,
) -> LibraryCandidateList | None:
    logger.info(
        "Starting web search orchestrator: queries=%d libraries_io_hits=%d top_k=%d",
        len(search_queries.queries),
        len(libraries_io_hits),
        top_k,
    )

    payload = json.dumps(
        {
            "source_library": source_library,
            "source_version": source_version,
            "search_queries": search_queries.queries,
            "libraries_io_hits": [h.model_dump() for h in libraries_io_hits],
            "top_k": top_k,
        },
        indent=2,
    )

    recursion_limit = max(24, int(os.getenv("CANDIDATE_RETRIEVAL_RECURSION_LIMIT", "48")))

    try:
        agent = build_orchestrator()
        result = agent.invoke(
            {"messages": [{"role": "user", "content": payload}]},
            config={"recursion_limit": recursion_limit},
        )
        parsed = _parse_structured_response(result)
        if parsed is not None and parsed.candidates:
            logger.info(
                "Orchestrator returned %d candidates",
                len(parsed.candidates),
            )
            return parsed

        logger.warning(
            "Orchestrator returned empty or invalid structured output"
        )
        return None
    except Exception as exc:
        logger.error("Orchestrator failed: %s", exc, exc_info=True)
        return None
