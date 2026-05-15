import os

from dotenv import load_dotenv
load_dotenv()

import agentops
from models import MigrationSpec, ValidationReport

from graph import pipeline_workflow
from utils import build_migration_spec, configure_log_file, close_log_file, log_graph_node_update, log_write

APP_NAME = os.getenv("APP_NAME", "migration-pipeline")


def run_pipeline(spec: MigrationSpec) -> ValidationReport | None:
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
        initial_state = {
            "migration_spec": spec.model_dump(mode="json"),
            "occurrence_manifest": None,
            "migration_plan": None,
            "execution_report": None,
            "validation_report": None,
            "baseline_test_report": None,
            "validation_iteration": 0,
            "retry_count": 0,
        }

        log_write("Starting migration pipeline...\n")
        final_state = None
        for update in pipeline_workflow.stream(initial_state, stream_mode="updates"):
            if not isinstance(update, dict):
                continue
            for node_name, node_update in update.items():
                log_write(f"\n{'=' * 60}\n  NODE: {node_name}\n{'=' * 60}")
                log_graph_node_update(node_name, node_update)
                if isinstance(node_update, dict):
                    final_state = (final_state or {}) | node_update

        if final_state is None:
            # Fallback to direct invoke if the stream emitted no updates.
            final_state = pipeline_workflow.invoke(initial_state)

        raw = final_state.get("validation_report") if isinstance(final_state, dict) else None
        if not raw:
            log_write("Pipeline finished without validation_report.")
            return None
        if isinstance(raw, ValidationReport):
            return raw
        if isinstance(raw, dict):
            return ValidationReport.model_validate(raw)
        if isinstance(raw, str):
            return ValidationReport.model_validate_json(raw)
        return ValidationReport.model_validate(raw)

    finally:
        close_log_file()


def main() -> None:
    spec = build_migration_spec()
    report = run_pipeline(spec)
    if report:
        log_write("\n=== PIPELINE COMPLETE ===")
        log_write(report.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
