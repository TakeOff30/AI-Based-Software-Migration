import json
from unittest.mock import patch

from langchain_core.messages import ToolMessage

from candidate_retrieval.models import LibrariesIoHit, QueryWebFindings, SearchQueries
from candidate_retrieval.run import (
    _extract_web_findings_from_result,
    _parse_structured_response,
    libraries_io_to_candidates,
    mixed_sources_to_candidates,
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


def test_extract_web_findings_from_subagent_tool_messages():
    finding = QueryWebFindings(
        query="pandas alternative",
        libraries=["polars"],
        evidence_urls=["https://example.com"],
    )
    extracted = _extract_web_findings_from_result(
        {
            "messages": [
                ToolMessage(content=finding.model_dump_json(), tool_call_id="1"),
            ]
        }
    )
    assert len(extracted) == 1
    assert extracted[0].libraries == ["polars"]


def test_mixed_sources_to_candidates_merges_libraries_io_and_web():
    hits = [
        LibrariesIoHit(name="polars", platform="pypi", rank=1),
        LibrariesIoHit(name="modin", platform="pypi", rank=2),
    ]
    web = [
        QueryWebFindings(query="alt", libraries=["vaex", "polars"]),
    ]
    result = mixed_sources_to_candidates(hits, web, top_k=4)

    names = [c.name for c in result.candidates]
    assert names == ["polars", "modin", "vaex"]
    assert result.candidates[0].sources == ["libraries_io"]
    assert result.candidates[2].sources == ["web"]


@patch("candidate_retrieval.run.build_orchestrator")
def test_run_web_search_orchestrator_returns_none_on_empty(mock_build):
    agent = mock_build.return_value
    agent.invoke.return_value = {"structured_response": {"candidates": []}, "messages": []}

    hits = [LibrariesIoHit(name="polars", platform="pypi", rank=1)]
    queries = SearchQueries(queries=["pandas alternative"])

    result, web_findings = run_web_search_orchestrator(
        "pandas",
        "1.5.3",
        queries,
        hits,
        top_k=5,
    )

    assert result is None
    assert web_findings == []
    payload = json.loads(agent.invoke.call_args[0][0]["messages"][0]["content"])
    assert payload["search_queries"] == ["pandas alternative"]
    assert "example_subagent_task" in payload


@patch("candidate_retrieval.run.build_orchestrator")
def test_run_web_search_orchestrator_returns_none_on_error(mock_build):
    mock_build.return_value.invoke.side_effect = RuntimeError("ollama down")

    hits = [LibrariesIoHit(name="modin", platform="pypi", rank=1)]
    queries = SearchQueries(queries=["alt"])

    result, web_findings = run_web_search_orchestrator(
        "pandas", "1.5.3", queries, hits, top_k=5
    )

    assert result is None
    assert web_findings == []
