from candidate_retrieval.models import SearchQueries


def test_from_keywords_builds_queries():
    result = SearchQueries.from_keywords(
        ["dataframe", "csv"],
        "pandas",
        k_queries=5,
    )
    assert len(result.queries) == 2
    assert "pandas" in result.queries[0]
    assert "dataframe" in result.queries[0]


def test_from_keywords_empty():
    assert SearchQueries.from_keywords([], "pandas").queries == []
