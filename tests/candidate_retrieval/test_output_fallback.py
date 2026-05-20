from unittest.mock import patch

from candidate_retrieval.models import LibrariesIoHit, SearchQueries
from candidate_retrieval.run import (
    _parse_structured_response,
    libraries_io_to_candidates,
    run_web_search_orchestrator,
)


def test_libraries_io_to_candidates_caps_top_k():
    hits = [
        LibrariesIoHit(name="polars", platform="pypi", rank=1),
        LibrariesIoHit(name="modin", platform="pypi", rank=2),
        LibrariesIoHit(name="vaex", platform="pypi", rank=3),
    ]
    result = libraries_io_to_candidates(hits, top_k=2)
    assert len(result.candidates) == 2
    assert result.candidates[0].sources == ["libraries_io"]


def test_parse_structured_response_from_dict():
    parsed = _parse_structured_response(
        {
            "structured_response": {
                "candidates": [
                    {
                        "name": "polars",
                        "sources": ["web"],
                        "rationale": "mentioned in search",
                    }
                ]
            }
        }
    )
    assert parsed is not None
    assert parsed.candidates[0].name == "polars"


@patch("candidate_retrieval.run.build_orchestrator")
def test_run_web_search_orchestrator_returns_none_on_empty(mock_build):
    agent = mock_build.return_value
    agent.invoke.return_value = {"structured_response": {"candidates": []}}

    hits = [LibrariesIoHit(name="polars", platform="pypi", rank=1)]
    queries = SearchQueries(queries=["pandas alternative"])

    result = run_web_search_orchestrator("pandas", "1.5.3", queries, hits, top_k=5)

    assert result is None


@patch("candidate_retrieval.run.build_orchestrator")
def test_run_web_search_orchestrator_returns_none_on_error(mock_build):
    mock_build.return_value.invoke.side_effect = RuntimeError("ollama down")

    hits = [LibrariesIoHit(name="modin", platform="pypi", rank=1)]
    queries = SearchQueries(queries=["alt"])

    result = run_web_search_orchestrator("pandas", "1.5.3", queries, hits, top_k=5)

    assert result is None
