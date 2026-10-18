"""Per-handoff web-search tools: hard budgets, duplicate and dead-search stops, page reads."""

import pytest

from graph.subagents import web_search as ws
from graph.subagents.web_search import WebSearchLimits, WebSearchToolContext, web_search_tools
from tools import knowledge
from tools.search_backend import EngineBlocked, NotRecorded, SearchResult, SearchUnavailable, active_backend, set_search_backend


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


def test_the_agent_gets_search_changelog_and_page_tools():
    assert {tool.name for tool in web_search_tools(_ctx())} == {"web_search", "fetch_changelog", "read_page"}


def test_searches_stop_at_the_budget_without_touching_the_network(backend):
    ctx = _ctx(max_searches=2)

    ctx.web_search("pandas append removed")
    ctx.web_search("pandas concat replacement")
    third = ctx.web_search("pandas 2.0 breaking changes")

    assert third["status"] == "budget_exhausted"
    assert "ResearchDigest" in third["message"]
    assert len(backend.queries) == 2


def test_a_repeated_query_is_refused_without_using_the_budget(backend):
    ctx = _ctx(max_searches=3)

    ctx.web_search("Pandas  append removed")
    repeated = ctx.web_search("pandas append REMOVED")

    assert repeated["status"] == "duplicate_query"
    assert backend.queries == ["Pandas  append removed"]
    assert ctx.searches_used == 1


def test_search_is_declared_unavailable_after_consecutive_blocks(backend):
    backend.fail = True
    ctx = _ctx(max_searches=6, max_consecutive_errors=2)

    assert ctx.web_search("q1")["status"] == "unavailable"
    assert ctx.web_search("q2")["status"] == "unavailable"
    third = ctx.web_search("q3")

    assert third["status"] == "search_unavailable"
    assert "read_page" in third["message"]
    assert len(backend.queries) == 2


def test_empty_answers_never_stop_the_search(backend):
    """Blocks looked like empty answers, so two "no results" stopped all research of the dspy run."""
    backend.empty = True
    ctx = _ctx(max_searches=6, max_consecutive_errors=2)

    statuses = [ctx.web_search(f"q{n}")["status"] for n in range(4)]

    assert statuses == ["success"] * 4
    assert (ctx.successful_searches, ctx.empty_searches) == (0, 4)


def test_a_snapshot_miss_does_not_count_toward_the_stop(monkeypatch):
    monkeypatch.setattr(ws.knowledge, "web_search", lambda query, max_results: {"status": "not_recorded", "message": "m"})
    ctx = _ctx(max_searches=6, max_consecutive_errors=1)

    statuses = [ctx.web_search(f"q{n}")["status"] for n in range(3)]

    assert statuses == ["not_recorded"] * 3
    assert ctx.unavailable_searches == 0


def test_a_successful_search_resets_the_block_streak(backend):
    ctx = _ctx(max_searches=6, max_consecutive_errors=2)
    backend.fail = True
    ctx.web_search("q1")
    backend.fail = False
    ctx.web_search("q2")
    backend.fail = True
    ctx.web_search("q3")

    assert ctx.web_search("q4")["status"] == "unavailable"


def test_read_page_still_works_after_search_stopped(backend, monkeypatch):
    monkeypatch.setattr(ws.knowledge, "fetch_page_text", lambda url: "from any_llm import completion\n")
    backend.fail = True
    ctx = _ctx(max_searches=6, max_consecutive_errors=1)
    ctx.web_search("q1")

    assert ctx.web_search("q2")["status"] == "search_unavailable"
    assert ctx.read_page("https://pypi.org/project/any-llm-sdk/1.12.1/")["status"] == "success"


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


def test_reading_on_in_an_opened_page_does_not_use_the_page_budget(monkeypatch):
    """A page comes in windows of lines; the code example of a docs page is rarely in the first one."""
    page = "".join(f"line {i}\n" for i in range(1, 401))
    monkeypatch.setattr(ws.knowledge, "fetch_page_text", lambda url: page)
    ctx = _ctx(max_pages=1)

    first = ctx.read_page("https://www.python-httpx.org/advanced/authentication/")
    second = ctx.read_page("https://www.python-httpx.org/advanced/authentication/", start_line=151)

    assert first["returned_lines"] == "1-150" and "start_line=151" in first["note"]
    assert second["status"] == "success" and second["text"].startswith("line 151\n")


def test_read_page_reports_an_unreachable_page(monkeypatch):
    monkeypatch.setattr(ws.knowledge, "fetch_page_text", lambda url: None)

    page = _ctx().read_page("https://down.example")

    assert page["status"] == "error"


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


def test_a_page_missing_from_the_snapshot_is_not_an_error(monkeypatch):
    def replay_miss(url):
        raise NotRecorded("snapshot has no web_page entry")

    monkeypatch.setattr(ws.knowledge, "fetch_page_text", replay_miss)

    page = _ctx().read_page("https://never-recorded.example")

    assert page["status"] == "not_recorded"


def test_tool_schemas_expose_only_the_model_facing_arguments():
    schemas = {tool.name: set(tool.args) for tool in web_search_tools(_ctx())}

    assert schemas == {
        "web_search": {"query", "max_results"},
        "read_page": {"url", "start_line"},
        "fetch_changelog": {"package_name", "from_version", "to_version"},
    }


def test_a_substitution_target_readme_is_read_without_using_the_page_budget(monkeypatch):
    readme = "".join(f"line {n}\n" for n in range(1, 201))
    monkeypatch.setattr(ws.knowledge, "fetch_release_docs", lambda name, version: {"description": readme, "project_urls": {}})
    ctx = WebSearchToolContext(limits=WebSearchLimits(max_pages=0), releases={"any-llm-sdk": "1.12.1"})

    first = ctx.read_package_readme("any-llm-sdk")
    rest = ctx.read_package_readme("any-llm-sdk", start_line=151)

    assert first["status"] == "success" and first["version"] == "1.12.1" and first["text"].startswith("line 1\n")
    assert rest["text"].startswith("line 151\n")
    assert ctx.pages_used == 0


def test_a_readme_outside_the_targets_is_refused():
    ctx = WebSearchToolContext(releases={"any-llm-sdk": "1.12.1"})

    assert ctx.read_package_readme("litellm")["status"] == "error"


def test_the_readme_tool_is_offered_only_with_target_releases():
    names = {tool.name for tool in web_search_tools(WebSearchToolContext(releases={"openai": "2.8.0"}), "substitution")}

    assert names == {"web_search", "read_page", "read_package_readme"}
