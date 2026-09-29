"""OpenRouter provider routing is pinned from the environment for reproducible runs."""

import pytest

from utils.agent_utils import AGENT_TEMPERATURE, make_chat_model
from utils.llm_config import load_llm_settings


@pytest.fixture
def openrouter_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("MODEL", "deepseek/deepseek-v4.1-flash")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)


def test_openrouter_routing_is_read_from_the_environment(openrouter_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_PROVIDER", '{"quantizations": ["fp8"], "allow_fallbacks": false}')

    assert load_llm_settings().provider_routing == {"quantizations": ["fp8"], "allow_fallbacks": False}


def test_openrouter_routing_is_unset_by_default(openrouter_env, monkeypatch):
    monkeypatch.delenv("OPENROUTER_PROVIDER", raising=False)

    assert load_llm_settings().provider_routing is None


def test_routing_is_ignored_for_other_providers(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("MODEL", "qwen3.6:35b")
    monkeypatch.setenv("OPENROUTER_PROVIDER", '{"quantizations": ["fp8"]}')

    assert load_llm_settings().provider_routing is None


def test_openrouter_chat_model_sends_the_pinned_routing(openrouter_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_PROVIDER", '{"quantizations": ["fp8"], "allow_fallbacks": false}')

    model = make_chat_model(temperature=AGENT_TEMPERATURE)

    assert model.extra_body == {"provider": {"quantizations": ["fp8"], "allow_fallbacks": False}}
    assert model.temperature == 0.0


def test_openrouter_routing_must_be_a_json_object(openrouter_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_PROVIDER", '"fp8"')

    with pytest.raises(ValueError, match="OPENROUTER_PROVIDER"):
        load_llm_settings()
