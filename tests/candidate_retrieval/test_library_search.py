from candidate_retrieval.graph.library_search import (
    build_search_task_prompt,
    codeql_members_from_rows,
)
from candidate_retrieval.models import SearchQueries
from candidate_retrieval.run import build_orchestrator_payload


def test_build_search_task_prompt_includes_context():
    prompt = build_search_task_prompt(
        "sphinx alternatives python",
        source_library="Sphinx",
        source_version="1.5.2",
        capabilities=["generate documentation", "parse RST files"],
        codeql_members=["build", "setup"],
    )

    assert "Sphinx 1.5.2" in prompt
    assert "sphinx alternatives python" in prompt
    assert "generate documentation" in prompt
    assert "build, setup" in prompt


def test_codeql_members_from_rows_deduplicates():
    rows = [
        {"memberName": "build"},
        {"memberName": "build"},
        {"col1": "setup"},
    ]
    assert codeql_members_from_rows(rows) == ["build", "setup"]


def test_orchestrator_payload_includes_search_context():
    payload = build_orchestrator_payload(
        "Sphinx",
        "1.5.2",
        SearchQueries(queries=["sphinx alternatives python"]),
        [],
        capabilities=["generate documentation"],
        codeql_rows=[{"memberName": "build"}],
        top_k=5,
    )

    assert "search_queries" in payload
    assert "example_subagent_task" in payload
    assert "Sphinx 1.5.2" in payload
    assert "generate documentation" in payload
