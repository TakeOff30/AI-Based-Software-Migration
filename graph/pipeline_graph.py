from langgraph.graph import StateGraph, START, END
from models.pipeline_state import PipelineState

from .code_retriever_node import code_retriever_node
from .code_migrator_node import migrate_code_node
from .migration_executor_node import execute_migration_node
from .migration_validator_node import validate_migration_node


def _route_after_validation(state: PipelineState) -> str:
    report = state.validation_report
    if report is None:
        return "migrate_code"
    if report.next_action in ("success", "abort"):
        return "end_pipeline"
    return "migrate_code"


def _build_pipeline():
    """
    LangGraph migration pipeline with ADK-equivalent loop semantics.
    """
    pipeline = StateGraph(PipelineState)
    pipeline.add_node("retrieve_code", code_retriever_node)
    pipeline.add_node("migrate_code", migrate_code_node)
    pipeline.add_node("execute_migration", execute_migration_node)
    pipeline.add_node("validate_migration", validate_migration_node)

    pipeline.add_edge(START, "retrieve_code")
    pipeline.add_edge("retrieve_code", "migrate_code")
    pipeline.add_edge("migrate_code", "execute_migration")
    pipeline.add_edge("execute_migration", "validate_migration")
    pipeline.add_conditional_edges(
        "validate_migration",
        _route_after_validation,
        {
            "migrate_code": "migrate_code",
            "end_pipeline": END,
        },
    )
    return pipeline


pipeline_workflow = _build_pipeline().compile()