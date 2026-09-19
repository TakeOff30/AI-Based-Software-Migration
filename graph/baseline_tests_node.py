import logging
from typing import Any

from models.pipeline_state import PipelineState
from tools import execution

logger = logging.getLogger(__name__)

# Same tail bound as validator so logs stay comparable.
_BASELINE_TAIL_LINES = 2500


def baseline_tests_node(state: PipelineState) -> dict[str, Any]:
    """Run the suite once before retrieval; attach raw result for CodeRetriever."""
    spec = state.migration_spec
    result = execution.run_tests(
        spec.test_command,
        str(spec.target_repo_path),
        timeout_seconds=spec.test_timeout_s,
        truncate_tail_lines=_BASELINE_TAIL_LINES,
    )
    if isinstance(result, dict) and result.get("status") != "success":
        logger.warning(
            "Baseline tests could not run: %s",
            result.get("message", result),
        )
    return {"baseline_test_report": result}
