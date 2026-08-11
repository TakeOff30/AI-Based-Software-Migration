import json
import logging
import os

from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from candidate_retrieval.graph.agents import build_orchestrator
from candidate_retrieval.graph.library_search import (
    build_search_task_prompt,
    codeql_members_from_rows,
)
from candidate_retrieval.models import (
    LibrariesIoHit,
    LibraryCandidate,
    LibraryCandidateList,
    QueryWebFindings,
    SearchQueries,
)

logger = logging.getLogger(__name__)


def libraries_io_to_candidates(
    hits: list[LibrariesIoHit],
    *,
    top_k: int,
) -> LibraryCandidateList:
    return mixed_sources_to_candidates(hits, [], top_k=top_k)


def mixed_sources_to_candidates(
    libraries_io_hits: list[LibrariesIoHit],
    web_findings: list[QueryWebFindings],
    *,
    top_k: int,
) -> LibraryCandidateList:
    """Build candidates from Libraries.io hits and web findings without an LLM."""
    candidates: list[LibraryCandidate] = []
    seen: set[str] = set()

    for hit in libraries_io_hits:
        key = hit.name.lower()
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            LibraryCandidate(
                name=hit.name,
                sources=["libraries_io"],
                rationale=(
                    f"Libraries.io match (platform={hit.platform}, rank={hit.rank})"
                ),
            )
        )
        if len(candidates) >= top_k:
            return LibraryCandidateList(candidates=candidates)

    for finding in web_findings:
        for library in finding.libraries:
            key = library.lower()
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                LibraryCandidate(
                    name=library,
                    sources=["web"],
                    rationale=f"Mentioned in web search for: {finding.query}",
                )
            )
            if len(candidates) >= top_k:
                return LibraryCandidateList(candidates=candidates)

    return LibraryCandidateList(candidates=candidates)


def build_orchestrator_payload(
    source_library: str,
    source_version: str,
    search_queries: SearchQueries,
    libraries_io_hits: list[LibrariesIoHit],
    *,
    capabilities: list[str] | None = None,
    codeql_rows: list[dict[str, str]] | None = None,
    top_k: int = 10,
) -> str:
    members = codeql_members_from_rows(codeql_rows)
    example_query = search_queries.queries[0] if search_queries.queries else ""
    example_task = build_search_task_prompt(
        example_query or f"{source_library} alternatives python",
        source_library=source_library,
        source_version=source_version,
        capabilities=capabilities,
        codeql_members=members or None,
    )

    return json.dumps(
        {
            "source_library": source_library,
            "source_version": source_version,
            "search_queries": search_queries.queries,
            "capabilities": capabilities or [],
            "codeql_members": members,
            "libraries_io_hits": [h.model_dump() for h in libraries_io_hits],
            "example_subagent_task": example_task,
            "top_k": top_k,
        },
        indent=2,
    )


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


def _extract_web_findings_from_result(result: dict) -> list[QueryWebFindings]:
    """Parse library_search subagent ToolMessages from an orchestrator invoke result."""
    findings: list[QueryWebFindings] = []
    for message in result.get("messages") or []:
        if not isinstance(message, ToolMessage):
            continue
        content = message.content
        if not isinstance(content, str) or not content.strip():
            continue
        try:
            payload = json.loads(content)
            findings.append(QueryWebFindings.model_validate(payload))
        except (json.JSONDecodeError, ValidationError, TypeError):
            continue
    return findings


def run_web_search_orchestrator(
    source_library: str,
    source_version: str,
    search_queries: SearchQueries,
    libraries_io_hits: list[LibrariesIoHit],
    *,
    capabilities: list[str] | None = None,
    codeql_rows: list[dict[str, str]] | None = None,
    top_k: int = 10,
) -> tuple[LibraryCandidateList | None, list[QueryWebFindings]]:
    logger.info(
        "Starting web search orchestrator: queries=%d libraries_io_hits=%d top_k=%d",
        len(search_queries.queries),
        len(libraries_io_hits),
        top_k,
    )

    payload = build_orchestrator_payload(
        source_library,
        source_version,
        search_queries,
        libraries_io_hits,
        capabilities=capabilities,
        codeql_rows=codeql_rows,
        top_k=top_k,
    )

    recursion_limit = max(48, int(os.getenv("CANDIDATE_RETRIEVAL_RECURSION_LIMIT", "64")))

    try:
        agent = build_orchestrator()
        result = agent.invoke(
            {"messages": [{"role": "user", "content": payload}]},
            config={"recursion_limit": recursion_limit},
        )
        web_findings = _extract_web_findings_from_result(result)
        parsed = _parse_structured_response(result)
        if parsed is not None and parsed.candidates:
            logger.info(
                "Orchestrator returned %d candidates (%d library_search tasks)",
                len(parsed.candidates),
                len(web_findings),
            )
            return parsed, web_findings

        logger.warning(
            "Orchestrator returned empty or invalid structured output "
            "(%d library_search findings captured)",
            len(web_findings),
        )
        return None, web_findings
    except Exception as exc:
        logger.error("Orchestrator failed: %s", exc, exc_info=True)
        return None, []
