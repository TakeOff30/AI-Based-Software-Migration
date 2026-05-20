import logging

from graph.structured_output import coerce_structured_output

from candidate_retrieval.models import SearchQueries, SemanticKeywords
from candidate_retrieval.system_prompts import keyword_extractor_system_prompt
from utils.agent_utils import make_chat_ollama

logger = logging.getLogger(__name__)

_KEYWORD_MODEL = make_chat_ollama(temperature=0.1)


def build_search_queries(
    semantic: SemanticKeywords,
    source_library: str,
    *,
    k_queries: int = 6,
) -> SearchQueries:
    if semantic.search_queries:
        return SearchQueries(queries=semantic.search_queries[:k_queries])
    return SearchQueries.from_keywords(
        semantic.keywords,
        source_library,
        k_queries=k_queries,
    )


def extract_keywords(
    codeql_rows: list[dict[str, str]],
    source_library: str,
    source_version: str,
    *,
    k_queries: int = 6,
) -> tuple[SemanticKeywords, SearchQueries]:
    logger.info(
        "Extracting semantic keywords for library=%s version=%s",
        source_library,
        source_version,
    )

    findings = {
        "source_library": source_library,
        "source_version": source_version,
        "codeql_usage": codeql_rows,
    }
    semantic = coerce_structured_output(
        _KEYWORD_MODEL,
        SemanticKeywords,
        keyword_extractor_system_prompt,
        findings,
        formatter_name="keyword_extractor",
    )
    queries = build_search_queries(semantic, source_library, k_queries=k_queries)

    logger.info(
        "Keyword extraction complete: keywords=%d capabilities=%d queries=%d",
        len(semantic.keywords),
        len(semantic.capabilities),
        len(queries.queries),
    )
    return semantic, queries
