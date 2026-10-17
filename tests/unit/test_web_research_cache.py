"""WEB_SEARCH_CACHE_MODE: record the web-search agent's lookups once, replay them later."""

import pytest

from graph.web_research_cache import configure_web_research_from_env
from tools import knowledge
from tools.search_backend import (
    LiveDDGSBackend,
    RecordedSearchBackend,
    SearchResult,
    active_backend,
    set_search_backend,
)


@pytest.fixture(autouse=True)
def restore_globals():
    backend = active_backend()
    config = knowledge._config
    yield
    set_search_backend(backend)
    knowledge._config = config


def test_live_mode_leaves_the_live_backend_and_no_cache(monkeypatch):
    monkeypatch.delenv("WEB_SEARCH_CACHE_MODE", raising=False)

    configure_web_research_from_env()

    assert isinstance(active_backend(), LiveDDGSBackend)
    assert knowledge._config.cache is None


def test_record_mode_routes_search_and_page_reads_through_one_store(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_SEARCH_CACHE_MODE", "record")
    monkeypatch.setenv("WEB_SEARCH_CACHE_DIR", str(tmp_path))

    configure_web_research_from_env()

    assert isinstance(active_backend(), RecordedSearchBackend)
    assert knowledge._config.cache is not None


def test_an_unknown_mode_fails_fast(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_CACHE_MODE", "sometimes")

    with pytest.raises(ValueError):
        configure_web_research_from_env()


def _record_then_replay(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_SEARCH_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("WEB_SEARCH_CACHE_MODE", "record")
    configure_web_research_from_env()
    yield
    monkeypatch.setenv("WEB_SEARCH_CACHE_MODE", "replay")
    configure_web_research_from_env()
    yield


def test_search_results_and_pages_are_replayed_without_the_network(monkeypatch, tmp_path):
    network = []

    def live_search(self, query, max_results):
        network.append(query)
        return [SearchResult(title="PyYAML 5.1", url="https://pyyaml.example/load", snippet="Loader")]

    def live_page(url):
        network.append(url)
        return "yaml.load now requires Loader="

    monkeypatch.setattr(LiveDDGSBackend, "search", live_search)
    monkeypatch.setattr(knowledge, "_fetch_page_text", live_page)
    phases = _record_then_replay(monkeypatch, tmp_path)

    next(phases)
    recorded = (knowledge.web_search("pyyaml load Loader"), knowledge.fetch_page_text("https://pyyaml.example/load"))
    next(phases)
    replayed = (knowledge.web_search("pyyaml load Loader"), knowledge.fetch_page_text("https://pyyaml.example/load"))

    assert replayed == recorded
    assert network == ["pyyaml load Loader", "https://pyyaml.example/load"]


def test_a_replay_miss_is_a_not_recorded_result_never_a_live_call(monkeypatch, tmp_path):
    network = []
    monkeypatch.setattr(LiveDDGSBackend, "search", lambda self, q, n: network.append(q) or [])
    monkeypatch.setenv("WEB_SEARCH_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("WEB_SEARCH_CACHE_MODE", "replay")
    configure_web_research_from_env()

    result = knowledge.web_search("never recorded")

    assert result["status"] == "not_recorded"
    assert network == []
