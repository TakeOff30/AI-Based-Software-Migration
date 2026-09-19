import os

from langgraph.graph import StateGraph, START, END
from models.pipeline_state import PipelineState

from .api_status_node import annotate_manifest_node
from .baseline_tests_node import baseline_tests_node
from .code_migrator_node import migrate_code_node, migration_plan_formatter_node
from .migration_executor_node import execute_migration_node
from .migration_validator_node import validate_migration_node

#: Env var selecting the retrieval strategy; see `resolve_code_retriever`.
CODE_RETRIEVER_ENV = "CODE_RETRIEVER"
RETRIEVER_CODEQL = "codeql"
RETRIEVER_LLM = "llm"
_RETRIEVERS = (RETRIEVER_CODEQL, RETRIEVER_LLM)


def resolve_code_retriever(name: str | None = None) -> str:
    """`codeql` (default) or `llm`, from the argument or ``CODE_RETRIEVER``."""
    chosen = (name or os.getenv(CODE_RETRIEVER_ENV) or RETRIEVER_CODEQL).strip().lower()
    if chosen not in _RETRIEVERS:
        raise ValueError(
            f"{CODE_RETRIEVER_ENV}={chosen!r} is not one of {', '.join(_RETRIEVERS)}"
        )
    return chosen


def _route_after_validation(state: PipelineState) -> str:
    report = state.validation_report
    if report is None:
        return "migrate_code"
    if report.next_action in ("success", "abort"):
        return "end_pipeline"
    return "migrate_code"


def _add_retrieval(pipeline: StateGraph, retriever: str) -> str:
    """Add the retrieval node(s); return the node that hands off to the migrator."""
    if retriever == RETRIEVER_LLM:
        # Imported here so the default graph never builds the retriever's LLM clients.
        from .llm_code_retriever_node import llm_code_retriever_node, manifest_formatter_node

        pipeline.add_node("retrieve_code", llm_code_retriever_node)
        pipeline.add_node("format_manifest", manifest_formatter_node)
        pipeline.add_edge("retrieve_code", "format_manifest")
        return "format_manifest"

    from .code_retriever_node import code_retriever_node

    pipeline.add_node("retrieve_code", code_retriever_node)
    return "retrieve_code"


def _build_pipeline(retriever: str) -> StateGraph:
    """
    LangGraph migration pipeline.

    Retrieval is either a deterministic CodeQL scan that builds the
    OccurrenceManifest directly, or the earlier ReAct retriever followed by a
    structured-output formatter. Either way `annotate_manifest` then marks each
    row removed/kept/unknown against the package's API surface at both
    versions. The migrator is a ReAct worker whose
    compute_diff outputs are assembled into the MigrationPlan without a model.
    The retry loop on validation failure re-runs only the
    migrator -> executor -> validator path.
    """
    pipeline = StateGraph(PipelineState)
    pipeline.add_node("baseline_tests", baseline_tests_node)
    pipeline.add_node("annotate_manifest", annotate_manifest_node)
    pipeline.add_node("migrate_code", migrate_code_node)
    pipeline.add_node("format_plan", migration_plan_formatter_node)
    pipeline.add_node("execute_migration", execute_migration_node)
    pipeline.add_node("validate_migration", validate_migration_node)

    pipeline.add_edge(START, "baseline_tests")
    pipeline.add_edge("baseline_tests", "retrieve_code")
    manifest_node = _add_retrieval(pipeline, retriever)
    pipeline.add_edge(manifest_node, "annotate_manifest")
    pipeline.add_edge("annotate_manifest", "migrate_code")
    pipeline.add_edge("migrate_code", "format_plan")
    pipeline.add_edge("format_plan", "execute_migration")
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


def build_pipeline_workflow(retriever: str | None = None):
    return _build_pipeline(resolve_code_retriever(retriever)).compile()


pipeline_workflow = build_pipeline_workflow()
