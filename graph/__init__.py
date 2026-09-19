"""LangGraph migration pipeline.

Public names are loaded lazily so importing submodules (e.g. for unit tests) does
not force every node to build LLM clients or require ``MODEL`` at import time.
"""

__all__ = [
    "pipeline_workflow",
    "build_pipeline_workflow",
    "code_retriever_node",
    "llm_code_retriever_node",
    "manifest_formatter_node",
    "migrate_code_node",
    "migration_plan_formatter_node",
    "execute_migration_node",
    "validate_migration_node",
]


def __getattr__(name: str):
    if name == "pipeline_workflow":
        from .pipeline_graph import pipeline_workflow

        return pipeline_workflow
    if name == "build_pipeline_workflow":
        from .pipeline_graph import build_pipeline_workflow

        return build_pipeline_workflow
    if name == "code_retriever_node":
        from .code_retriever_node import code_retriever_node

        return code_retriever_node
    if name == "llm_code_retriever_node":
        from .llm_code_retriever_node import llm_code_retriever_node

        return llm_code_retriever_node
    if name == "manifest_formatter_node":
        from .llm_code_retriever_node import manifest_formatter_node

        return manifest_formatter_node
    if name == "migrate_code_node":
        from .code_migrator_node import migrate_code_node

        return migrate_code_node
    if name == "migration_plan_formatter_node":
        from .code_migrator_node import migration_plan_formatter_node

        return migration_plan_formatter_node
    if name == "execute_migration_node":
        from .migration_executor_node import execute_migration_node

        return execute_migration_node
    if name == "validate_migration_node":
        from .migration_validator_node import validate_migration_node

        return validate_migration_node
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
