"""LangGraph orchestrator workflow."""

__all__ = ["orchestrator_workflow"]


def __getattr__(name: str):
    if name == "orchestrator_workflow":
        from .orchestrator_graph import orchestrator_workflow

        return orchestrator_workflow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
