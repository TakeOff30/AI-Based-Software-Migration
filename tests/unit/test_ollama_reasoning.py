"""A reasoning model must get its own reasoning back on the next call of an agent loop."""

import pytest

from utils.agent_utils import make_chat_model, ollama_reasoning


@pytest.mark.parametrize(
    "raw, expected",
    [(None, None), ("", None), ("true", True), ("off", False), ("high", "high")],
)
def test_ollama_reasoning_reads_the_environment(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("OLLAMA_REASONING", raising=False)
    else:
        monkeypatch.setenv("OLLAMA_REASONING", raw)

    assert ollama_reasoning() == expected


def test_the_ollama_client_keeps_reasoning_when_asked(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_REASONING", "true")

    assert make_chat_model(temperature=0.1).reasoning is True
