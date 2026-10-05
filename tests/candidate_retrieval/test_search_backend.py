from unittest.mock import patch

import pytest

from tools import knowledge
from tools.search_backend import (
    LiveDDGSBackend,
    SearchResult,
    active_backend,
    doc_id_for,
    set_search_backend,
    use_backend,
)


class RecordingBackend:
    """Minimal `SearchBackend`; also proves the protocol needs nothing more."""

    def __init__(self, results=None, documents=None):
        self.results = results or []
        self.documents = documents or {}
        self.queries: list[tuple[str, int]] = []

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        self.queries.append((query, max_results))
        return list(self.results[:max_results])

    def get_document(self, doc_id: str) -> str | None:
        return self.documents.get(doc_id)


@pytest.fixture(autouse=True)
def restore_default_backend():
    original = active_backend()
    yield
    set_search_backend(original)


class TestLiveDDGSBackend:
    def search_with(self, hits):
        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.text.return_value = hits
            return LiveDDGSBackend().search("pandas alternatives", max_results=5)

    def test_maps_ddgs_hits_onto_search_results(self):
        results = self.search_with(
            [{"title": "Polars", "href": "https://polars.rs", "body": "DataFrames"}]
        )

        assert results == [
            SearchResult(
                title="Polars",
                url="https://polars.rs",
                snippet="DataFrames",
                doc_id=doc_id_for("https://polars.rs"),
            )
        ]

    def test_live_results_carry_a_citable_doc_id(self):
        """The agents are asked to cite doc_ids, so live mode must supply them too."""
        results = self.search_with(
            [{"title": "Polars", "href": "https://polars.rs/guide/", "body": "s"}]
        )

        # Derived from the URL, so the same citation resolves once the page is frozen.
        assert results[0].doc_id == doc_id_for("https://polars.rs/guide")
        assert "doc_id" in results[0].as_payload()

    def test_tolerates_missing_fields(self):
        assert self.search_with([{}]) == [SearchResult(title="", url="", snippet="")]

    def test_tries_the_configured_engines_in_order_until_one_answers(self, monkeypatch):
        """ddgs queries two engines at once and drops a slow one's answer when the other fails."""
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yandex,bing,brave")
        answers = {
            "yandex": RuntimeError("No results found."),
            "bing": [{"title": "Auth", "href": "https://www.python-httpx.org/advanced/authentication/", "body": "b"}],
        }

        def text(query, max_results, backend):
            answer = answers[backend]
            if isinstance(answer, Exception):
                raise answer
            return answer

        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.text.side_effect = text
            results = LiveDDGSBackend().search("httpx BasicAuth", max_results=5)

        assert [r.title for r in results] == ["Auth"]
        assert [c.kwargs["backend"] for c in ddgs_cls.return_value.text.call_args_list] == ["yandex", "bing"]

    def test_the_last_error_is_raised_when_no_engine_answers(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yandex,bing")
        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.text.side_effect = RuntimeError("No results found.")
            with pytest.raises(RuntimeError):
                LiveDDGSBackend().search("httpx BasicAuth", max_results=5)

    def test_engines_default_to_the_library_choice(self, monkeypatch):
        monkeypatch.delenv("WEB_SEARCH_BACKENDS", raising=False)
        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.text.return_value = []
            LiveDDGSBackend().search("httpx BasicAuth", max_results=5)

        assert ddgs_cls.return_value.text.call_args.kwargs["backend"] == "auto"

    def test_has_no_documents_to_fetch(self):
        assert LiveDDGSBackend().get_document("anything") is None


class TestBackendRegistry:
    def test_default_backend_is_live(self):
        assert isinstance(active_backend(), LiveDDGSBackend)

    def test_use_backend_restores_the_previous_one(self):
        backend = RecordingBackend()
        with use_backend(backend):
            assert active_backend() is backend
        assert isinstance(active_backend(), LiveDDGSBackend)


class TestWebSearchTool:
    def test_delegates_to_the_active_backend(self):
        backend = RecordingBackend(
            results=[SearchResult(title="Polars", url="https://polars.rs", snippet="fast")]
        )
        set_search_backend(backend)

        payload = knowledge.web_search("pandas alternatives", max_results=3)

        assert backend.queries == [("pandas alternatives", 3)]
        assert payload == {
            "status": "success",
            "results": [
                {"title": "Polars", "url": "https://polars.rs", "snippet": "fast"}
            ],
            "total": 1,
        }

    def test_exposes_doc_ids_so_evidence_can_be_cited(self):
        set_search_backend(
            RecordingBackend(
                results=[
                    SearchResult(title="P", url="u", snippet="s", doc_id="3f9a"),
                ]
            )
        )

        payload = knowledge.web_search("q")

        assert payload["results"][0]["doc_id"] == "3f9a"

    def test_reports_backend_failure_without_raising(self):
        class Broken:
            def search(self, query, max_results):
                raise RuntimeError("ddgs down")

            def get_document(self, doc_id):
                return None

        set_search_backend(Broken())

        payload = knowledge.web_search("q")

        assert payload["status"] == "error"
        assert "ddgs down" in payload["message"]


class TestGetDocumentTool:
    def test_returns_full_text_for_a_known_doc(self):
        set_search_backend(RecordingBackend(documents={"3f9a": "full page text"}))

        assert knowledge.get_document("3f9a") == {
            "status": "success",
            "doc_id": "3f9a",
            "text": "full page text",
        }

    def test_reports_unknown_docs(self):
        set_search_backend(RecordingBackend())

        payload = knowledge.get_document("missing")

        assert payload["status"] == "error"
        assert "missing" in payload["message"]



class _DictCache:
    def __init__(self):
        self.store = {}

    def fetch(self, source, key, fetcher):
        if (source, key) not in self.store:
            self.store[(source, key)] = fetcher()
        return self.store[(source, key)]


class _CountingBackend:
    def __init__(self):
        self.calls = 0

    def search(self, query, max_results):
        from tools.search_backend import SearchResult

        self.calls += 1
        return [SearchResult(title="t", url="https://x.example/a", snippet="s", doc_id="d1")]

    def get_document(self, doc_id):
        self.calls += 1
        return "full text"


def test_recorded_backend_replays_search_and_documents_from_the_cache():
    from tools.search_backend import RecordedSearchBackend

    inner = _CountingBackend()
    backend = RecordedSearchBackend(inner, _DictCache())

    first = backend.search("httpx migration", 3)
    second = backend.search("httpx migration", 3)
    assert first == second
    assert first[0].doc_id == "d1"
    assert backend.get_document("d1") == "full text"
    assert backend.get_document("d1") == "full text"
    assert inner.calls == 2


class TestSearchDeadline:
    def test_a_hanging_backend_yields_a_search_error_not_a_hung_pipeline(self, monkeypatch):
        import time

        from tools import knowledge

        class Hanging:
            def search(self, query, max_results):
                time.sleep(30)
                return []

        monkeypatch.setattr(knowledge, "active_backend", lambda: Hanging())
        monkeypatch.setattr(knowledge, "lookup_timeout_seconds", lambda: 0.2)

        result = knowledge.web_search("anything")

        assert result["status"] == "error"
        assert "timed out" in result["message"]

    def test_live_backend_hands_ddgs_a_timeout(self):
        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.__enter__.return_value.text.return_value = []
            LiveDDGSBackend(timeout_seconds=7).search("q", max_results=1)

        assert ddgs_cls.call_args.kwargs.get("timeout") == 7


class TestLiveDDGSBackendConcurrency:
    """Eight parallel `web_search` tool calls froze the interpreter: each call built its
    own DDGS (a Rust HTTP client) while the library lazily imported itself under a class
    lock. One client per backend, built once, and a bounded number of searches in flight."""

    def test_the_client_is_built_once_across_concurrent_searches(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        constructions = []
        lock = threading.Lock()

        class FakeDDGS:
            def __init__(self, **kwargs):
                with lock:
                    constructions.append(kwargs)

            def text(self, query, max_results, **_):
                return [{"title": query, "href": f"https://x/{query}", "body": ""}]

        with patch("tools.search_backend.DDGS", FakeDDGS):
            backend = LiveDDGSBackend(timeout_seconds=7)
            with ThreadPoolExecutor(8) as pool:
                results = list(pool.map(lambda q: backend.search(q, 3), [f"q{i}" for i in range(16)]))

        assert len(constructions) == 1 and constructions[0] == {"timeout": 7}
        assert sorted(r[0].title for r in results) == sorted(f"q{i}" for i in range(16))

    def test_searches_in_flight_are_bounded(self):
        import threading, time
        from concurrent.futures import ThreadPoolExecutor

        in_flight, peak = 0, 0
        lock = threading.Lock()

        class SlowDDGS:
            def __init__(self, **kwargs):
                pass

            def text(self, query, max_results, **_):
                nonlocal in_flight, peak
                with lock:
                    in_flight += 1
                    peak = max(peak, in_flight)
                time.sleep(0.05)
                with lock:
                    in_flight -= 1
                return []

        with patch("tools.search_backend.DDGS", SlowDDGS):
            backend = LiveDDGSBackend(max_concurrent=2)
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda q: backend.search(q, 3), [f"q{i}" for i in range(8)]))

        assert peak == 2


def test_engine_requests_are_spaced_by_the_minimum_interval(monkeypatch):
    """Engines block a host that sends a burst; one query every few seconds keeps answering."""
    import time

    monkeypatch.setenv("WEB_SEARCH_MIN_INTERVAL_S", "0.2")
    monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yandex,bing")
    starts: list[float] = []

    def text(query, max_results, backend):
        starts.append(time.monotonic())
        if backend == "yandex":
            raise RuntimeError("No results found.")
        return [{"title": query, "href": "https://x", "body": ""}]

    with patch("tools.search_backend.DDGS") as ddgs_cls:
        ddgs_cls.return_value.text.side_effect = text
        backend = LiveDDGSBackend()
        backend.search("a", max_results=5)
        backend.search("b", max_results=5)

    gaps = [later - earlier for earlier, later in zip(starts, starts[1:])]
    assert len(starts) == 4 and min(gaps) >= 0.19
