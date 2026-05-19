from candidate_retrieval.graph.keyword_extractor import build_search_queries
from candidate_retrieval.models import SemanticKeywords


def test_build_search_queries_uses_llm_queries_when_present():
    semantic = SemanticKeywords(
        keywords=["dataframe"],
        search_queries=["polars vs pandas dataframe", "python dataframe library"],
    )
    result = build_search_queries(semantic, "pandas", k_queries=6)
    assert result.queries == [
        "polars vs pandas dataframe",
        "python dataframe library",
    ]


def test_build_search_queries_falls_back_to_keywords():
    semantic = SemanticKeywords(keywords=["csv", "dataframe"])
    result = build_search_queries(semantic, "pandas", k_queries=2)
    assert len(result.queries) == 2
    assert "pandas" in result.queries[0]
