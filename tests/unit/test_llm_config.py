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


@pytest.fixture
def gemini_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_API_KEY", "gm-test")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def test_gemini_is_served_by_the_native_client(gemini_env, monkeypatch):
    """Gemini 3 rejects the next turn unless each tool call's thought signature is sent back;
    the OpenAI-compatible endpoint drops it, the native client keeps it."""
    from langchain_google_genai import ChatGoogleGenerativeAI

    monkeypatch.setenv("LLM_TIMEOUT", "900")

    model = make_chat_model(temperature=AGENT_TEMPERATURE, num_predict=32768)

    assert isinstance(model, ChatGoogleGenerativeAI)
    assert model.model == "gemini-3.8-flash"
    assert model.temperature == AGENT_TEMPERATURE
    assert model.max_output_tokens == 32768
    assert model.timeout == 900.0
    assert model.google_api_key.get_secret_value() == "gm-test"


def test_gemini_needs_its_own_key(gemini_env, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        load_llm_settings()
