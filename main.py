import os

from dotenv import load_dotenv
load_dotenv()

import agentops
from models import Blackboard, MigrationOutcome, MigrationSpec

from graph import orchestrator_workflow
from utils import build_migration_spec, configure_log_file, close_log_file, log_graph_node_update, log_write

APP_NAME = os.getenv("APP_NAME", "migration-pipeline")


def run_pipeline(spec: MigrationSpec) -> MigrationOutcome | None:
    log_path = configure_log_file()
    log_write(f"Log file: {log_path}")

    try:
        agentops_key = os.getenv("AGENTOPS_API_KEY")
        if agentops_key:
            os.environ.setdefault("AGENTOPS_LOGGING_TO_FILE", "FALSE")
            try:
                agentops.init(agentops_key, default_tags=[APP_NAME])
            except Exception as exc:
                log_write(f"AgentOps init failed; continuing without AgentOps: {exc}")

        board = Blackboard(spec=spec)
        initial_state = {"blackboard": board.model_dump(mode="json")}

        log_write("Starting migration orchestrator pipeline...\n")
        final_state = None
        for update in orchestrator_workflow.stream(initial_state, stream_mode="updates"):
            if not isinstance(update, dict):
                continue
            for node_name, node_update in update.items():
                log_write(f"\n{'=' * 60}\n  NODE: {node_name}\n{'=' * 60}")
                log_graph_node_update(node_name, node_update)
                if isinstance(node_update, dict):
                    final_state = (final_state or {}) | node_update

        if final_state is None:
            final_state = orchestrator_workflow.invoke(initial_state)

        raw = final_state.get("outcome") if isinstance(final_state, dict) else None
        if not raw:
            log_write("Pipeline finished without outcome.")
            return None
        if isinstance(raw, MigrationOutcome):
            outcome = raw
        elif isinstance(raw, dict):
            outcome = MigrationOutcome.model_validate(raw)
        else:
            outcome = MigrationOutcome.model_validate(raw)

        log_write("\n=== PIPELINE OUTCOME ===")
        log_write(outcome.model_dump_json(indent=2))
        return outcome

    finally:
        close_log_file()


def main() -> None:
    spec = build_migration_spec()
    outcome = run_pipeline(spec)
    if outcome:
        log_write("\n=== PIPELINE COMPLETE ===")
        log_write(outcome.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
