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


