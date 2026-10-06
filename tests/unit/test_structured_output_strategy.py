"""Agents that end with a structured answer must keep their tools on every provider.

With a model whose profile allows native structured output (OpenRouter), LangChain asks the
provider for JSON on every call, and the web-search agent answered with empty notes without
searching. With Ollama it used a tool for the answer. The strategy is now explicit.
"""

import pytest
from langchain.agents.structured_output import ToolStrategy

from graph import orchestrator_delegate as od
from models import Blackboard, ProposedPatch, ProposedPatchBatch
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetTracker


class _Built(Exception):
    pass


@pytest.mark.parametrize("invoke", ["invoke_web_search", "invoke_patch_reviewer"])
def test_structured_answers_are_a_tool_call(monkeypatch, invoke):
    captured = {}

    def fake_create_agent(**kwargs):
        captured.update(kwargs)
        raise _Built

    monkeypatch.setattr(od, "create_agent", fake_create_agent)
    board = Blackboard(spec=minimal_migration_spec())
    board.proposed = ProposedPatchBatch(
        wave_id=1, patches=[ProposedPatch(file_path="a.py", unified_diff="", occurrence_ids=[], rationale="")]
    )
    with pytest.raises(_Built):
        getattr(od, invoke)(board, BudgetTracker(board))

    assert isinstance(captured["response_format"], ToolStrategy)
