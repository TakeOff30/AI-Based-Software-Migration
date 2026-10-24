"""Per-handoff web-search tools: hard budgets, duplicate and dead-search stops, page reads."""

import pytest

from graph.subagents import web_search as ws
from graph.subagents.web_search import WebSearchLimits, WebSearchToolContext
from tools.search_backend import EngineBlocked, SearchResult, SearchUnavailable, active_backend, set_search_backend


class _Backend:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.empty = False
        self.queries: list[str] = []

    def search(self, query, max_results):
        self.queries.append(query)
        if self.fail:
            raise SearchUnavailable({"yahoo": EngineBlocked("yahoo", 429)})
        if self.empty:
            return []
        return [SearchResult(title=query, url=f"https://x.example/{len(self.queries)}", snippet="s")]

    def get_document(self, doc_id):
        return None


@pytest.fixture
def backend():
    original = active_backend()
    fake = _Backend()
    set_search_backend(fake)
    yield fake
    set_search_backend(original)


def _ctx(**limits) -> WebSearchToolContext:
    return WebSearchToolContext(limits=WebSearchLimits(**limits))


def test_searches_stop_at_the_budget_without_touching_the_network(backend):
    ctx = _ctx(max_searches=2)

    ctx.web_search("pandas append removed")
    ctx.web_search("pandas concat replacement")
    third = ctx.web_search("pandas 2.0 breaking changes")

    assert third["status"] == "budget_exhausted"
    assert "ResearchDigest" in third["message"]
    assert len(backend.queries) == 2


def test_read_page_is_capped_and_cached_per_url(monkeypatch):
    fetched = []

    def fake_fetch(url):
        fetched.append(url)
        return "x" * 100

    monkeypatch.setattr(ws.knowledge, "fetch_page_text", fake_fetch)
    ctx = _ctx(max_pages=1, page_max_chars=40)

    first = ctx.read_page("https://docs.example/changes")
    again = ctx.read_page("https://docs.example/changes")
    other = ctx.read_page("https://docs.example/other")

    assert first["status"] == "success" and first["text"] == "x" * 40 and first["truncated"] is True
    assert again == first
    assert fetched == ["https://docs.example/changes"]
    assert other["status"] == "budget_exhausted"


def test_fetch_changelog_returns_the_window_of_the_version_range_and_uses_the_page_budget(monkeypatch):
    content = "Version 9.0\nnewer stuff\n" + "Version 3.1.1\nthe fix\n" + "y" * 500 + "Version 2.3.0\nold"
    monkeypatch.setattr(
        ws.knowledge,
        "fetch_changelog",
        lambda package_name, from_version, to_version: {
            "status": "success",
            "package": package_name,
            "changelog_content": content,
            "content_available": True,
        },
    )
    ctx = _ctx(max_pages=1, page_max_chars=30)

    changelog = ctx.fetch_changelog("flask", "2.3.0", "3.1.1")
    second = ctx.fetch_changelog("werkzeug", "2.0.0", "3.0.0")

    assert changelog["changelog_content"] == content[content.index("3.1.1"):][:30]
    assert changelog["truncated"] is True
    assert second["status"] == "budget_exhausted"


