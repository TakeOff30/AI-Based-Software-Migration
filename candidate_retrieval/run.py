"""Web discovery stage: ask the orchestrator to name and label candidates.

The orchestrator is a discovery device, not a ranker. It receives no security
metrics and returns only names, relation labels and the evidence ids behind them;
everything after this stage is deterministic. A candidate whose citations cannot be
resolved is dropped here, so an unsupported name never reaches the ranking.
"""

from __future__ import annotations

import json
import logging
import os

from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from candidate_retrieval.ecosystems import Ecosystem
from candidate_retrieval.graph.agents import build_orchestrator
from candidate_retrieval.graph.library_search import (
    build_search_task_prompt,
    codeql_members_from_rows,
)
from candidate_retrieval.models import (
    LibrariesIoHit,
    QueryWebFindings,
    RelationLabel,
    SearchQueries,
    WebCandidate,
    WebCandidateSet,
)

logger = logging.getLogger(__name__)

DEFAULT_RECURSION_LIMIT = 64


class OrchestratorFailed(RuntimeError):
    """Discovery produced nothing usable. The run fails rather than degrading silently."""


def build_orchestrator_payload(
    ecosystem: Ecosystem,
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
        example_query or f"{source_library} alternatives",
        source_library=source_library,
        source_version=source_version,
        capabilities=capabilities,
        codeql_members=members or None,
    )

    return json.dumps(
        {
            "ecosystem": ecosystem.name,
            "source_library": source_library,
            "source_version": source_version,
            "search_queries": search_queries.queries,
            "capabilities": capabilities or [],
            "codeql_members": members,
            "libraries_io_hits": [hit.model_dump() for hit in libraries_io_hits],
            "example_subagent_task": example_task,
            "top_k": top_k,
            "relation_labels": [label.value for label in RelationLabel],
        },
        indent=2,
    )


def recursion_limit() -> int:
    return int(os.getenv("CANDIDATE_RETRIEVAL_RECURSION_LIMIT", str(DEFAULT_RECURSION_LIMIT)))


def subagent_findings(result: dict) -> list[QueryWebFindings]:
    """`library_search` results, recovered from the orchestrator's tool messages."""
    findings: list[QueryWebFindings] = []
    for message in result.get("messages") or []:
        if not isinstance(message, ToolMessage):
            continue
        content = message.content
        if not isinstance(content, str) or not content.strip():
            continue
        try:
            findings.append(QueryWebFindings.model_validate(json.loads(content)))
        except (json.JSONDecodeError, ValidationError, TypeError):
            continue
    return findings


def parse_candidate_set(result: dict) -> WebCandidateSet | None:
    structured = result.get("structured_response")
    if isinstance(structured, WebCandidateSet):
        return structured
    if isinstance(structured, dict):
        try:
            return WebCandidateSet.model_validate(structured)
        except ValidationError:
            return None
    return None


def merge_candidates(
    ecosystem: Ecosystem,
    candidate_set: WebCandidateSet,
    findings: list[QueryWebFindings],
) -> list[WebCandidate]:
    """One entry per package, with the citations from every angle that named it.

    Subagent findings are merged in because the orchestrator's own summary routinely
    drops evidence ids its subagents collected.
    """
    merged: dict[str, WebCandidate] = {}

    for candidate in list(candidate_set.candidates) + [
        candidate for finding in findings for candidate in finding.candidates
    ]:
        try:
            name = ecosystem.canonical(candidate.name)
        except ValueError:
            logger.debug("Dropping unusable candidate name %r", candidate.name)
            continue

        existing = merged.get(name)
        if existing is None:
            merged[name] = candidate.model_copy(update={"name": name})
            continue

        existing.evidence_ids = sorted(set(existing.evidence_ids) | set(candidate.evidence_ids))
        if existing.version is None:
            existing.version = candidate.version

    return [merged[name] for name in sorted(merged)]


def keep_cited(
    candidates: list[WebCandidate],
    known_evidence_ids: set[str] | None,
) -> list[WebCandidate]:
    """Drop uncited candidates, and citations that do not resolve in the corpus.

    `known_evidence_ids` is None in live mode, where results carry no doc ids and
    citations cannot be checked; the requirement to cite *something* still holds.
    """
    kept: list[WebCandidate] = []
    for candidate in candidates:
        evidence_ids = candidate.evidence_ids
        if known_evidence_ids is not None:
            evidence_ids = [eid for eid in evidence_ids if eid in known_evidence_ids]
        if not evidence_ids:
            logger.info("Dropping %s: no resolvable evidence", candidate.name)
            continue
        kept.append(candidate.model_copy(update={"evidence_ids": evidence_ids}))
    return kept


def discover_web_candidates(
    ecosystem: Ecosystem,
    source_library: str,
    source_version: str,
    search_queries: SearchQueries,
    libraries_io_hits: list[LibrariesIoHit],
    *,
    capabilities: list[str] | None = None,
    codeql_rows: list[dict[str, str]] | None = None,
    top_k: int = 10,
    known_evidence_ids: set[str] | None = None,
    callbacks: list | None = None,
) -> list[WebCandidate]:
    logger.info(
        "Web discovery: ecosystem=%s library=%s queries=%d",
        ecosystem.name,
        source_library,
        len(search_queries.queries),
    )

    payload = build_orchestrator_payload(
        ecosystem,
        source_library,
        source_version,
        search_queries,
        libraries_io_hits,
        capabilities=capabilities,
        codeql_rows=codeql_rows,
        top_k=top_k,
    )

    result = build_orchestrator().invoke(
        {"messages": [{"role": "user", "content": payload}]},
        config={"recursion_limit": recursion_limit(), "callbacks": callbacks or []},
    )

    findings = subagent_findings(result)
    candidate_set = parse_candidate_set(result) or WebCandidateSet()
    if not candidate_set.candidates and not findings:
        raise OrchestratorFailed(
            f"orchestrator returned no candidates for {source_library} {source_version}"
        )

    candidates = keep_cited(
        merge_candidates(ecosystem, candidate_set, findings), known_evidence_ids
    )
    logger.info(
        "Web discovery complete: %d candidates from %d search tasks",
        len(candidates),
        len(findings),
    )
    return candidates
