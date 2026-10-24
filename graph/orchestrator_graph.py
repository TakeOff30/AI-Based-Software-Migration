"""Top-level LangGraph: baseline → target library → deep orchestrator → END."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .baseline_blackboard_node import baseline_blackboard_node
from .deep_orchestrator import run_deep_orchestrator_node
from .target_library_node import target_library_node


class OrchestratorPipelineState(TypedDict, total=False):
    blackboard: dict[str, Any]
    outcome: dict[str, Any] | None


def build_orchestrator_pipeline():
    graph = StateGraph(OrchestratorPipelineState)
    graph.add_node("baseline_tests", baseline_blackboard_node)
    graph.add_node("target_library", target_library_node)
    graph.add_node("deep_orchestrator", run_deep_orchestrator_node)
    graph.add_edge(START, "baseline_tests")
    graph.add_edge("baseline_tests", "target_library")
    graph.add_edge("target_library", "deep_orchestrator")
    graph.add_edge("deep_orchestrator", END)
    return graph


orchestrator_workflow = build_orchestrator_pipeline().compile()
