import os
import time
from typing import Callable

from dotenv import load_dotenv
load_dotenv()

from langchain_core.callbacks import BaseCallbackHandler

from models import Blackboard, MigrationOutcome, MigrationSpec, OccurrenceManifest, PipelineOutcome

from graph import orchestrator_workflow
from graph.web_research_cache import configure_web_research_from_env
from utils import build_migration_spec, configure_log_file, close_log_file, log_graph_node_update, log_write

APP_NAME = os.getenv("APP_NAME", "migration-pipeline")


def run_pipeline(
    spec: MigrationSpec,
    *,
    callbacks: list[BaseCallbackHandler] | None = None,
    on_update: Callable[[str, dict], None] | None = None,
) -> PipelineOutcome:
    """Run the orchestrator once; return its outcome with the manifest it worked from.

    `callbacks` reach every agent and tool call of the run (the orchestrator forwards
    them to its subagents); `on_update` receives each graph node's state update.
    """
    log_path = configure_log_file()
    log_write(f"Log file: {log_path}")
    log_write(f"Web search cache mode: {configure_web_research_from_env().value}")
    started = time.perf_counter()

    try:
        board = Blackboard(spec=spec)
        initial_state = {"blackboard": board.model_dump(mode="json")}

        log_write("Starting migration orchestrator pipeline...\n")
        stream_config = {
            "metadata": {
                "run_name": "orchestrator_workflow",
                "app": APP_NAME,
                "spec_repo": str(spec.target_repo_path),
            },
            "tags": [APP_NAME, "orchestrator"],
            "configurable": {"study_callbacks": list(callbacks or [])},
        }
        final_state = None
        for update in orchestrator_workflow.stream(
            initial_state,
            stream_mode="updates",
            config=stream_config,
        ):
            if not isinstance(update, dict):
                continue
            for node_name, node_update in update.items():
                log_graph_node_update(node_name, node_update)
                if on_update is not None and isinstance(node_update, dict):
                    on_update(node_name, node_update)
                if isinstance(node_update, dict):
                    final_state = (final_state or {}) | node_update

        if final_state is None:
            final_state = orchestrator_workflow.invoke(initial_state)

        outcome = _outcome_from(final_state)
        board_state = _board_from(final_state)
        manifest = _manifest_from(board_state)
        if outcome is None:
            log_write("Pipeline finished without outcome.")
        else:
            log_write("\n=== PIPELINE OUTCOME ===")
            log_write(outcome.model_dump_json(indent=2))
        return PipelineOutcome(
            outcome=outcome,
            occurrence_manifest=manifest,
            remaining_removed=_field_from(board_state, "remaining_removed"),
            duration_seconds=time.perf_counter() - started,
            test_edit_policy=spec.test_edit_policy,
            test_edits=_field_from(board_state, "test_edit_log") or [],
        )

    finally:
        close_log_file()


def _outcome_from(final_state) -> MigrationOutcome | None:
    raw = final_state.get("outcome") if isinstance(final_state, dict) else None
    if not raw:
        return None
    return raw if isinstance(raw, MigrationOutcome) else MigrationOutcome.model_validate(raw)


def _board_from(final_state):
    return final_state.get("blackboard") if isinstance(final_state, dict) else None


def _field_from(board, name: str):
    if board is None:
        return None
    return board.get(name) if isinstance(board, dict) else getattr(board, name, None)


def _manifest_from(board) -> OccurrenceManifest | None:
    """The reviewer's manifest: the pre-rescan copy when a rescan replaced it, else the current one."""
    raw = _field_from(board, "reviewed_manifest") or _field_from(board, "manifest")
    if not raw:
        return None
    return raw if isinstance(raw, OccurrenceManifest) else OccurrenceManifest.model_validate(raw)


def main() -> None:
    spec = build_migration_spec()
    result = run_pipeline(spec)
    if result.outcome:
        log_write("\n=== PIPELINE COMPLETE ===")
        log_write(result.outcome.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
