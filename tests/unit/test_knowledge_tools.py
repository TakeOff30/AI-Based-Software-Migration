"""`fetch_changelog` honours the configured ecosystem and lookup cache."""

import pytest

from tools import knowledge


class DictCache:
    def __init__(self):
        self.store: dict[tuple[str, str], object] = {}
        self.fetches = 0

    def fetch(self, source, key, fetcher):
        if (source, key) not in self.store:
            self.fetches += 1
            self.store[(source, key)] = fetcher()
        return self.store[(source, key)]


@pytest.fixture(autouse=True)
def reset_config():
    yield
    knowledge.configure()


def test_maven_ecosystem_returns_an_unsupported_note_without_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network must not be touched")

    monkeypatch.setattr(knowledge.httpx, "get", boom)
    knowledge.configure(ecosystem="maven")

    result = knowledge.fetch_changelog("org.springframework:spring-core", "5.3.0", "6.0.0")

    assert result["status"] == "success"
    assert result["content_available"] is False
    assert "maven" in result["note"]


def test_cache_serves_the_second_lookup_without_network(monkeypatch):
    calls = {"n": 0}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"info": {"project_urls": {}}}

    def fake_get(url, **kwargs):
        calls["n"] += 1
        return Response()

    monkeypatch.setattr(knowledge.httpx, "get", fake_get)
    cache = DictCache()
    knowledge.configure(ecosystem="pypi", cache=cache)

    first = knowledge.fetch_changelog("requests", "2.0", "3.0")
    second = knowledge.fetch_changelog("requests", "2.0", "3.0")

    assert first == second
    assert calls["n"] == 1
    assert cache.fetches == 1


def test_a_meta_refresh_redirect_is_followed_to_the_page_with_text():
    pages = {
        "https://mozilla-ai.github.io/any-llm/": knowledge.FetchedPage(
            "https://mozilla-ai.github.io/any-llm/", '<html><head><meta http-equiv="refresh" content="0; url=en/1.12.1/"></head></html>', "text/html"
        ),
        "https://mozilla-ai.github.io/any-llm/en/1.12.1/": knowledge.FetchedPage(
            "https://mozilla-ai.github.io/any-llm/en/1.12.1/", "<html><body><main><p>from any_llm import completion</p></main></body></html>", "text/html"
        ),
    }

    text = knowledge._fetch_page_text("https://mozilla-ai.github.io/any-llm/", get=pages.get)

    assert text == "from any_llm import completion"


def test_an_unreachable_page_is_not_recorded(monkeypatch):
    cache = DictCache()
    knowledge.configure(cache=cache)
    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: None)

    assert knowledge.fetch_page_text("https://down.example/") is None
    assert cache.store == {}


class _PyPIResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


RELEASE = {
    "info": {
        "version": "1.12.1",
        "summary": "Communicate with any LLM provider",
        "description": "# any-llm\n\n```python\nfrom any_llm import completion\n```\n",
        "description_content_type": "text/markdown",
        "project_urls": {
            "Documentation": "https://mozilla-ai.github.io/any-llm/",
            "Issues": "https://github.com/mozilla-ai/any-llm/issues",
            "Repository": "https://github.com/mozilla-ai/any-llm",
        },
    },
    "urls": [{"filename": "any_llm_sdk-1.12.1-py3-none-any.whl"}],
}


def test_release_docs_come_from_the_versioned_pypi_json_through_the_cache(monkeypatch):
    """The unversioned URL describes the newest release (1.37.0), not the one the project pins."""
    requested = []
    monkeypatch.setattr(knowledge.httpx, "get", lambda url, **kwargs: requested.append(url) or _PyPIResponse(RELEASE))
    cache = DictCache()
    knowledge.configure(cache=cache)

    docs = knowledge.fetch_release_docs("any-llm-sdk", "1.12.1")
    again = knowledge.fetch_release_docs("any-llm-sdk", "1.12.1")

    assert requested == ["https://pypi.org/pypi/any-llm-sdk/1.12.1/json"]
    assert docs == again
    assert docs["description"].startswith("# any-llm")
    assert docs["project_urls"]["Repository"] == "https://github.com/mozilla-ai/any-llm"
    assert "urls" not in docs
