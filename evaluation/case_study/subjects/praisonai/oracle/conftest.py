import pytest

from fake_provider import FakeProvider, start

pytest_plugins = ["case_study_oracle_guard"]


@pytest.fixture
def provider(monkeypatch):
    fake = FakeProvider()
    server = start(fake)
    # Some code paths do not forward base_url; the standard OpenAI variables catch those too.
    monkeypatch.setenv("OPENAI_BASE_URL", fake.url)
    monkeypatch.setenv("OPENAI_API_BASE", fake.url)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def ollama_provider(monkeypatch):
    """The same fake server behind an /ollama/ path, which PraisonAI treats as an Ollama endpoint."""
    fake = FakeProvider()
    server = start(fake, prefix="/ollama")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    yield fake
    server.shutdown()
    server.server_close()
