"""A reasoning model must get its own reasoning back on the next call of an agent loop."""

import pytest

from utils.agent_utils import llm_reasoning, make_chat_model, openrouter_reasoning


@pytest.mark.parametrize(
    "raw, expected",
    [(None, None), ("", None), ("true", True), ("off", False), ("high", "high")],
)
def test_llm_reasoning_reads_the_environment(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("LLM_REASONING", raising=False)
    else:
        monkeypatch.setenv("LLM_REASONING", raw)

    assert llm_reasoning() == expected


@pytest.mark.parametrize(
    "setting, expected",
    [(None, None), (True, {"enabled": True}), (False, {"enabled": False}), ("high", {"effort": "high"})],
)
def test_the_setting_maps_onto_openrouter_reasoning(setting, expected):
    assert openrouter_reasoning(setting) == expected


def test_the_ollama_client_keeps_reasoning_when_asked(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_REASONING", "true")

    assert make_chat_model(temperature=0.1).reasoning is True


def test_the_openrouter_client_keeps_reasoning_when_asked(monkeypatch):
    """ChatOpenAI drops OpenRouter's `reasoning` fields; ChatOpenRouter keeps and resends them."""
    pytest.importorskip("langchain_openrouter")
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("MODEL", "nvidia/nemotron-3-super-120b-a12b:free")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_REASONING", "true")
    monkeypatch.setenv("LLM_TIMEOUT", "600")

    model = make_chat_model(temperature=0.1, num_predict=32768)

    assert type(model).__name__ == "ChatOpenRouter"
    assert model.reasoning == {"enabled": True}
    assert (model.max_tokens, model.request_timeout) == (32768, 600_000)
