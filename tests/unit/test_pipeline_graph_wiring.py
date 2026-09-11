from graph.pipeline_graph import pipeline_workflow


def test_manifest_formatter_is_gone_and_retrieval_feeds_the_migrator():
    graph = pipeline_workflow.get_graph()
    edges = {(edge.source, edge.target) for edge in graph.edges}

    assert "format_manifest" not in graph.nodes
    assert ("retrieve_code", "migrate_code") in edges
    assert ("baseline_tests", "retrieve_code") in edges
