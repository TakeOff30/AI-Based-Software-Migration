"""`run_pipeline` hands study callbacks to the orchestrator node and reports every update."""

from pathlib import Path

import main
from models import MigrationSpec, SBOMDiff


class FakeWorkflow:
    def __init__(self):
        self.config = None

    def stream(self, state, config=None, stream_mode=None):
        self.config = config
        yield {"baseline_tests": {"blackboard": state["blackboard"]}}
        yield {"deep_orchestrator": {
            "blackboard": state["blackboard"],
            "outcome": {"status": "success", "tests_passed": True, "wave": 1, "reviewer_rounds": 1,
                        "fixer_iterations": 1, "llm_calls": 3},
        }}


def test_callbacks_and_updates_are_forwarded(monkeypatch, tmp_path: Path):
    workflow = FakeWorkflow()
    monkeypatch.setattr(main, "orchestrator_workflow", workflow)
    monkeypatch.setattr(main, "configure_log_file", lambda: tmp_path / "log")
    monkeypatch.setattr(main, "close_log_file", lambda: None)
    spec = MigrationSpec(
        migration_type="version", sbom_diff=SBOMDiff(), source_repo_path=tmp_path,
        target_repo_path=tmp_path, test_command="true", python_version="3.12",
    )
    seen: list[str] = []
    handler = object()

    outcome = main.run_pipeline(spec, callbacks=[handler], on_update=lambda node, _u: seen.append(node))

    assert workflow.config["configurable"]["study_callbacks"] == [handler]
    assert seen == ["baseline_tests", "deep_orchestrator"]
    assert outcome.succeeded is True
