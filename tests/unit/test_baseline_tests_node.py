"""Baseline node attaches ``run_tests`` payload before retrieval."""

from pathlib import Path
from unittest.mock import sentinel

import pytest

from graph.baseline_tests_node import baseline_tests_node
from models import MigrationSpec, SBOMDiff
from models.pipeline_state import PipelineState


def minimal_spec() -> MigrationSpec:
    return MigrationSpec(
        migration_type="version",
        sbom_diff=SBOMDiff(),
        source_repo_path=Path("/tmp/s"),
        target_repo_path=Path("/tmp/t"),
        test_command="pytest -q",
        python_version="3.12",
    )


def test_baseline_node_calls_run_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []

    def fake_run_tests(cmd: str, cwd: str, **kwargs: object) -> object:
        calls.append((cmd, cwd))
        return sentinel.baseline_payload

    monkeypatch.setattr(
        "graph.baseline_tests_node.execution.run_tests",
        fake_run_tests,
    )

    spec = minimal_spec()
    state = PipelineState(migration_spec=spec)
    out = baseline_tests_node(state)

    assert out == {"baseline_test_report": sentinel.baseline_payload}
    assert calls == [("pytest -q", str(spec.target_repo_path))]


def test_baseline_node_uses_the_spec_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake_run_tests(cmd: str, cwd: str, **kwargs: object) -> object:
        seen.update(kwargs)
        return {"status": "success", "passed": True, "raw_output": ""}

    monkeypatch.setattr("graph.baseline_tests_node.execution.run_tests", fake_run_tests)
    spec = minimal_spec().model_copy(update={"test_timeout_s": 900})

    baseline_tests_node(PipelineState(migration_spec=spec))

    assert seen["timeout_seconds"] == 900
