from uuid import uuid4

import pytest

from utils import pipeline_callbacks as pc


@pytest.fixture
def log_lines(monkeypatch):
    lines: list[str] = []

    def capture(line: str) -> None:
        lines.append(line)

    monkeypatch.setattr(pc, "write", capture)
    return lines


def test_resolve_run_name_prefers_lc_agent_name():
    name = pc.resolve_run_name(metadata={"lc_agent_name": "fixer_migrator_agent"})
    assert name == "fixer_migrator_agent"


def test_resolve_run_name_subagent_fallback():
    name = pc.resolve_run_name(
        metadata={},
        configurable={"ls_agent_type": "subagent"},
    )
    assert name == "subagent"


def test_on_tool_start_logs_task_handoff(log_lines):
    handler = pc.PipelineEventCallbackHandler()
    run_id = uuid4()
    handler.on_tool_start(
        {"name": "task"},
        "",
        run_id=run_id,
        metadata={"lc_agent_name": "migration_orchestrator"},
        inputs={"subagent_type": "code-reviewer-agent", "description": "review repo"},
    )
    assert any("TOOL CALL  task(" in line for line in log_lines)
    assert any("HANDOFF subagent=code-reviewer-agent" in line for line in log_lines)


def test_on_tool_end_logs_response(log_lines):
    handler = pc.PipelineEventCallbackHandler()
    run_id = uuid4()
    handler.on_tool_start(
        {"name": "compute_diff"},
        "",
        run_id=run_id,
        metadata={"lc_agent_name": "fixer_migrator_agent"},
        inputs={"file_path": "foo.py"},
    )
    handler.on_tool_end({"status": "ok"}, run_id=run_id, metadata={"lc_agent_name": "fixer_migrator_agent"})
    assert any("TOOL RESP  compute_diff:" in line for line in log_lines)


def test_build_pipeline_callbacks_includes_budget_handler():
    from utils.budget_tracker import BudgetTracker, LlmCallBudgetHandler
    from models import Blackboard
    from tests.conftest import minimal_migration_spec

    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board)
    handlers = pc.build_pipeline_callbacks(budget_tracker=tracker)
    assert any(isinstance(h, pc.PipelineEventCallbackHandler) for h in handlers)
    assert any(isinstance(h, LlmCallBudgetHandler) for h in handlers)
