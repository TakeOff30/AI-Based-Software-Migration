"""`run_pipeline` forwards callbacks into the graph and reports every update."""

from pathlib import Path

import main
from models import MigrationSpec, SBOMDiff, ValidationReport


class FakeWorkflow:
    def __init__(self):
        self.config = "unset"

    def stream(self, state, config=None, stream_mode=None):
        self.config = config
        report = ValidationReport(
            all_passed=True, failures=[], total_tests=1, passed_tests=1, failed_tests=0,
            next_action="success", iteration=0, raw_output="1 passed",
        )
        yield {"baseline_tests": {"baseline_test_report": {"passed": True}}}
        yield {"validate_migration": {"validation_report": report, "validation_iteration": 1}}


def test_callbacks_and_updates_are_forwarded(monkeypatch, tmp_path: Path):
    workflow = FakeWorkflow()
    monkeypatch.setattr(main, "pipeline_workflow", workflow)
    monkeypatch.setattr(main, "configure_log_file", lambda: tmp_path / "log")
    monkeypatch.setattr(main, "close_log_file", lambda: None)
    monkeypatch.delenv("AGENTOPS_API_KEY", raising=False)
    spec = MigrationSpec(
        migration_type="version", sbom_diff=SBOMDiff(), source_repo_path=tmp_path,
        target_repo_path=tmp_path, test_command="true", python_version="3.12",
    )
    seen: list[str] = []
    handler = object()

    outcome = main.run_pipeline(spec, callbacks=[handler], on_update=lambda node, _u: seen.append(node))

    assert workflow.config == {"callbacks": [handler]}
    assert seen == ["baseline_tests", "validate_migration"]
    assert outcome.succeeded is True
