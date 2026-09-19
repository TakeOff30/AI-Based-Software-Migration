import pytest

from graph.pipeline_graph import (
    CODE_RETRIEVER_ENV,
    build_pipeline_workflow,
    pipeline_workflow,
    resolve_code_retriever,
)


def _edges(workflow) -> set[tuple[str, str]]:
    return {(edge.source, edge.target) for edge in workflow.get_graph().edges}


def test_default_graph_annotates_the_codeql_manifest_before_the_migrator():
    graph = pipeline_workflow.get_graph()

    assert "format_manifest" not in graph.nodes
    assert ("retrieve_code", "annotate_manifest") in _edges(pipeline_workflow)
    assert ("annotate_manifest", "migrate_code") in _edges(pipeline_workflow)
    assert ("baseline_tests", "retrieve_code") in _edges(pipeline_workflow)


def test_llm_retriever_adds_the_manifest_formatter_between_retrieval_and_migration():
    workflow = build_pipeline_workflow("llm")
    edges = _edges(workflow)

    assert "format_manifest" in workflow.get_graph().nodes
    assert ("retrieve_code", "format_manifest") in edges
    assert ("format_manifest", "annotate_manifest") in edges
    assert ("annotate_manifest", "migrate_code") in edges
    assert ("retrieve_code", "migrate_code") not in edges


def test_retriever_is_selected_by_env_and_validated(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(CODE_RETRIEVER_ENV, raising=False)
    assert resolve_code_retriever() == "codeql"

    monkeypatch.setenv(CODE_RETRIEVER_ENV, " LLM ")
    assert resolve_code_retriever() == "llm"
    assert resolve_code_retriever("codeql") == "codeql"

    with pytest.raises(ValueError, match="CODE_RETRIEVER"):
        resolve_code_retriever("grep")
