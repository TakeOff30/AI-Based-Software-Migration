"""The orchestrator model sees only the pipeline's tools, whatever the provider."""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage

from graph import deep_orchestrator
from models import Blackboard
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetTracker


class _ProviderFakeChatModel(GenericFakeChatModel):
    """Answers without tool calls and records the tools each model call is bound with."""

    provider: str
    bound: list[set[str]] = []

    def _get_ls_params(self, stop=None, **kwargs):
        return {"ls_provider": self.provider, "ls_model_name": "fake-model"}

    def bind_tools(self, tools, **kwargs):
        self.bound.append({t.name if hasattr(t, "name") else t["function"]["name"] for t in tools})
        return self


@pytest.mark.parametrize("provider", ["openai", "ollama", "google_genai"])
def test_orchestrator_model_is_bound_only_to_the_pipeline_tools(monkeypatch, provider):
    """OpenRouter models report provider `openai`; deepagents' file, shell and task tools stayed exposed."""
    model = _ProviderFakeChatModel(provider=provider, messages=iter([AIMessage(content="done")]), bound=[])
    monkeypatch.setattr(deep_orchestrator, "make_chat_model", lambda **_kwargs: model)
    board = Blackboard(spec=minimal_migration_spec())

    deep_orchestrator.build_orchestrator_agent(board, BudgetTracker(board)).invoke(
        {"messages": [HumanMessage(content="migrate")]}
    )

    assert model.bound == [
        {
            "read_blackboard_status",
            "run_code_reviewer",
            "run_web_search",
            "run_fixer",
            "run_patch_reviewer",
        }
    ]


def test_the_orchestrator_prompt_describes_no_deep_agents_tool(monkeypatch):
    from system_prompts import orchestrator_system_prompt

    seen: list = []

    class _Recording(_ProviderFakeChatModel):
        def _generate(self, messages, *args, **kwargs):
            seen.append(messages)
            return super()._generate(messages, *args, **kwargs)

    model = _Recording(provider="google_genai", messages=iter([AIMessage(content="done")]), bound=[])
    monkeypatch.setattr(deep_orchestrator, "make_chat_model", lambda **_kwargs: model)
    board = Blackboard(spec=minimal_migration_spec())

    deep_orchestrator.build_orchestrator_agent(board, BudgetTracker(board)).invoke(
        {"messages": [HumanMessage(content="migrate")]}
    )

    [system, *_] = seen[0]
    assert system.content == orchestrator_system_prompt
