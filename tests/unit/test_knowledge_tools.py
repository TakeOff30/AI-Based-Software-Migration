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


PAGE = "".join(f"line {i}\n" for i in range(1, 401))


def test_read_page_returns_one_window_and_says_where_the_next_one_starts(monkeypatch):
    """Snippets of about 150 characters never showed the agent a code example to pass on."""
    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: PAGE)

    result = knowledge.read_page("https://oauthlib.readthedocs.io/en/latest/oauth1/client.html")

    assert result["status"] == "success" and result["total_lines"] == 400
    assert result["returned_lines"] == f"1-{knowledge.PAGE_WINDOW_LINES}"
    assert result["content"].startswith("line 1\n")
    assert f"start_line={knowledge.PAGE_WINDOW_LINES + 1}" in result["note"]


def test_read_page_from_a_later_line(monkeypatch):
    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: PAGE)

    result = knowledge.read_page("https://x.org/doc", start_line=391)

    assert result["returned_lines"] == "391-400" and "note" not in result


def test_read_page_reports_a_page_it_could_not_fetch(monkeypatch):
    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: None)

    assert knowledge.read_page("https://x.org/missing")["status"] == "error"


def test_read_page_goes_through_the_lookup_cache(monkeypatch):
    fetched = []
    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: fetched.append(url) or PAGE)
    knowledge.configure(cache=DictCache())

    knowledge.read_page("https://x.org/doc")
    knowledge.read_page("https://x.org/doc", start_line=151)

    assert fetched == ["https://x.org/doc"]


def test_a_changelog_is_returned_one_window_at_a_time(monkeypatch):
    """A GitHub changelog page put 20k tokens into one web-search turn."""

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"info": {"project_urls": {"Changelog": "https://github.com/encode/httpx/blob/master/CHANGELOG.md"}}}

    monkeypatch.setattr(knowledge.httpx, "get", lambda url, **kwargs: Response())
    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: PAGE)

    result = knowledge.fetch_changelog("httpx", "0.27.0", "0.28.1")

    assert result["content_available"] is True
    assert result["changelog_content"].count("\n") == knowledge.PAGE_WINDOW_LINES
    assert "read_page" in result["note"]
