import pytest

from tools import knowledge
from tools.search_backend import (
    LiveDDGSBackend,
    SearchResult,
    SearchUnavailable,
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


class _Hit:
    def __init__(self, title="", href="", body=""):
        self.title, self.href, self.body = title, href, body


class _Engine:
    """A ddgs engine that answers from a list of hits, or raises the exception it was given."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def search(self, query, **kwargs):
        self.calls += 1
        answer = self.answer(query) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return answer


def _live(engines, **kwargs) -> LiveDDGSBackend:
    return LiveDDGSBackend(engine_factory=lambda name, timeout: engines[name], **kwargs)


class TestLiveDDGSBackend:
    def search_with(self, hits, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo")
        return _live({"yahoo": _Engine(hits)}).search("pandas alternatives", max_results=5)

    def test_maps_engine_hits_onto_search_results(self, monkeypatch):
        results = self.search_with([_Hit("Polars", "https://polars.rs", "DataFrames, a pandas alternative")], monkeypatch)

        assert results == [
            SearchResult(
                title="Polars",
                url="https://polars.rs",
                snippet="DataFrames, a pandas alternative",
                doc_id=doc_id_for("https://polars.rs"),
            )
        ]

    def test_live_results_carry_a_citable_doc_id(self, monkeypatch):
        """The agents are asked to cite doc_ids, so live mode must supply them too."""
        results = self.search_with([_Hit("Polars", "https://polars.rs/guide/", "pandas")], monkeypatch)

        # Derived from the URL, so the same citation resolves once the page is frozen.
        assert results[0].doc_id == doc_id_for("https://polars.rs/guide")
        assert "doc_id" in results[0].as_payload()

    def test_tolerates_missing_fields(self, monkeypatch):
        assert self.search_with([_Hit("pandas")], monkeypatch) == [SearchResult(title="pandas", url="", snippet="")]

    def test_tries_the_configured_engines_in_order_until_one_answers(self, monkeypatch):
        """ddgs queries two engines at once and drops a slow one's answer when the other fails."""
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo,duckduckgo,brave")
        engines = {
            "yahoo": _Engine(RuntimeError("connection reset")),
            "duckduckgo": _Engine([_Hit("Auth", "https://www.python-httpx.org/advanced/authentication/", "b")]),
            "brave": _Engine([]),
        }

        results = _live(engines).search("httpx BasicAuth", max_results=5)

        assert [r.title for r in results] == ["Auth"]
        assert [engines[name].calls for name in ("yahoo", "duckduckgo", "brave")] == [1, 1, 0]

    def test_unavailability_is_raised_when_no_engine_answers(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo,duckduckgo")
        engines = {"yahoo": _Engine(RuntimeError("reset")), "duckduckgo": _Engine(RuntimeError("reset"))}

        with pytest.raises(SearchUnavailable):
            _live(engines).search("httpx BasicAuth", max_results=5)

    def test_auto_asks_the_engines_that_answered_this_host(self, monkeypatch):
        monkeypatch.delenv("WEB_SEARCH_BACKENDS", raising=False)

        assert LiveDDGSBackend.configured_backends() == LiveDDGSBackend.AUTO_ENGINES

    def test_an_engine_the_library_does_not_offer_is_refused(self, monkeypatch):
        """ddgs 9.16 dropped bing and yandex and then searched 'auto' instead, Wikipedia first."""
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo,bing")

        with pytest.raises(ValueError, match="bing"):
            LiveDDGSBackend()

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

        assert result["status"] == "timeout"
        assert "timed out" in result["message"]

    def test_live_backend_hands_the_engines_a_timeout(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo")
        timeouts = []
        backend = LiveDDGSBackend(timeout_seconds=7, engine_factory=lambda name, timeout: timeouts.append(timeout) or _Engine([]))

        backend.search("q", max_results=1)

        assert timeouts == [7]


class TestLiveDDGSBackendConcurrency:
    """Eight parallel `web_search` tool calls froze the interpreter: each call built its
    own DDGS (a Rust HTTP client) while the library lazily imported itself under a class
    lock. One engine per name, built once, and a bounded number of searches in flight."""

    def test_the_engine_is_built_once_across_concurrent_searches(self, monkeypatch):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo")
        constructions = []
        lock = threading.Lock()

        def factory(name, timeout):
            with lock:
                constructions.append((name, timeout))
            return _Engine(lambda query: [_Hit(query, f"https://x/{query}")])

        backend = LiveDDGSBackend(timeout_seconds=7, engine_factory=factory)
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda q: backend.search(q, 3), [f"q{i}" for i in range(16)]))

        assert constructions == [("yahoo", 7)]
        assert sorted(r[0].title for r in results) == sorted(f"q{i}" for i in range(16))

    def test_searches_in_flight_are_bounded(self, monkeypatch):
        import threading, time
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo")
        in_flight, peak = 0, 0
        lock = threading.Lock()

        def slow(query):
            nonlocal in_flight, peak
            with lock:
                in_flight += 1
                peak = max(peak, in_flight)
            time.sleep(0.05)
            with lock:
                in_flight -= 1
            return []

        backend = _live({"yahoo": _Engine(slow)}, max_concurrent=2)
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda q: backend.search(q, 3), [f"q{i}" for i in range(8)]))

        assert peak == 2


def test_engine_requests_are_spaced_by_the_minimum_interval(monkeypatch):
    """Engines block a host that sends a burst; one query every few seconds keeps answering."""
    import time

    monkeypatch.setenv("WEB_SEARCH_MIN_INTERVAL_S", "0.2")
    monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo,duckduckgo")
    starts: list[float] = []

    def failing(query):
        starts.append(time.monotonic())
        return RuntimeError("connection reset")

    def answering(query):
        starts.append(time.monotonic())
        return [_Hit(query, "https://x")]

    backend = _live({"yahoo": _Engine(failing), "duckduckgo": _Engine(answering)})
    backend.search("a", max_results=5)
    backend.search("b", max_results=5)

    gaps = [later - earlier for earlier, later in zip(starts, starts[1:])]
    assert len(starts) == 4 and min(gaps) >= 0.19


def test_a_search_no_engine_answered_is_asked_again_after_a_pause(monkeypatch):
    """Yahoo refused queries in bursts and answered the same query 5 results a minute later."""
    monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo")
    monkeypatch.setenv("WEB_SEARCH_RETRY_AFTER_S", "7")
    pauses: list[float] = []
    monkeypatch.setattr("tools.search_backend.time.sleep", pauses.append)
    answers = iter([RuntimeError("connection reset"), [_Hit("Clients", "https://www.python-httpx.org/advanced/clients/")]])

    results = _live({"yahoo": _Engine(lambda query: next(answers))}).search("httpx Client", max_results=5)

    assert [r.title for r in results] == ["Clients"] and 7.0 in pauses


def test_hits_that_share_no_word_with_the_query_are_dropped(monkeypatch):
    """Yahoo answered an OAuth query with an adult Reddit thread, and Gemini looped on it."""
    monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo")
    hits = [
        _Hit("Ultrawide porn? : r/ultrawidemasterrace", "https://www.reddit.com/r/ultrawidemasterrace/", "21:9"),
        _Hit("Requests-OAuthlib: OAuth for Humans", "https://requests-oauthlib.readthedocs.io/", "OAuth1Session"),
        _Hit("Clients", "https://www.python-httpx.org/advanced/clients/", "connection pooling"),
    ]
    results = _live({"yahoo": _Engine(hits)}).search("requests-oauthlib OAuth1Session replacement with httpx", max_results=5)

    assert [r.title for r in results] == ["Requests-OAuthlib: OAuth for Humans", "Clients"]


def test_an_engine_whose_hits_are_all_off_topic_counts_as_no_answer(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_BACKENDS", "yahoo,duckduckgo")
    engines = {
        "yahoo": _Engine([_Hit("Sane Magic Item Prices", "https://forums.giantitp.com/x", "Scimitar of Speed")]),
        "duckduckgo": _Engine([_Hit("Clients", "https://www.python-httpx.org/advanced/clients/", "pooling")]),
    }
    results = _live(engines).search("httpx Client connection pooling", max_results=5)

    assert [r.title for r in results] == ["Clients"]
