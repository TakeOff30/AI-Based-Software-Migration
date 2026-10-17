"""Pluggable backend for the `web_search` tool.

The agents always call the same tool. What changes between a discovery run and a
reproducible one is the object behind it: the live search engine, or a frozen
corpus. Keeping the seam here lets `tools.knowledge` depend on the abstraction
while corpus building stays in `candidate_retrieval`.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Protocol
from urllib.parse import urlsplit, urlunsplit

from ddgs.engines import ENGINES
from ddgs.engines.yahoo import Yahoo
from ddgs.results import TextResult

logger = logging.getLogger(__name__)


def canonical_url(url: str) -> str:
    """Normalised URL: the identity of a page, ignoring fragment and trailing slash."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def doc_id_for(url: str) -> str:
    """Stable id for a page, derived only from its URL.

    Because it is a pure function of the URL, a citation made during a live run
    still resolves once that page is frozen into a corpus.
    """
    return hashlib.sha256(canonical_url(url).encode("utf-8")).hexdigest()[:32]


_WORD = re.compile(r"[a-z0-9]+")
_COMMON_WORDS = frozenset({"and", "the", "for", "with", "from", "how", "use", "using", "into", "what", "when"})


def _terms(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.lower()) if len(word) > 2} - _COMMON_WORDS


def on_topic(hit: dict[str, Any], query: str) -> bool:
    """Whether a hit's title, text or URL shares at least one word with the query.

    Engines pad thin answers with unrelated pages: Yahoo answered an OAuth query with an adult
    Reddit thread and an httpx query with a forum post on magic item prices. A query without a
    word of three letters or more keeps every hit.
    """
    wanted = _terms(query)
    if not wanted:
        return True
    return bool(wanted & _terms(" ".join(str(hit.get(key, "")) for key in ("title", "body", "href"))))


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    #: Stable identifier of the backing page, derived from its URL. It is what a
    #: candidate cites as evidence, and is present in every mode so the agents are
    #: given the same contract live as on a frozen corpus.
    doc_id: str | None = None

    def as_payload(self) -> dict[str, str]:
        payload = {"title": self.title, "url": self.url, "snippet": self.snippet}
        if self.doc_id is not None:
            payload["doc_id"] = self.doc_id
        return payload


class SearchBackend(Protocol):
    def search(self, query: str, max_results: int) -> list[SearchResult]: ...

    def get_document(self, doc_id: str) -> str | None:
        """Full text behind a search result, or None when the backend has no corpus."""


class EngineError(RuntimeError):
    """A search engine did not answer: transport failure or an HTTP error page."""


class EngineBlocked(EngineError):
    """The engine refused this host (HTTP 202/403/429, or a captcha page). Not "no results"."""

    def __init__(self, engine: str, status: int, detail: str = "") -> None:
        super().__init__(f"{engine} blocked this host (HTTP {status}{', ' + detail if detail else ''})")
        self.engine = engine
        self.status = status


class SearchUnavailable(RuntimeError):
    """No engine answered the query: each one was blocked, cooling down, or failed in transport."""

    def __init__(self, failures: dict[str, Exception]) -> None:
        super().__init__("; ".join(f"{engine}: {error}" for engine, error in failures.items()) or "no engine configured")
        self.failures = failures
        self.blocked = [engine for engine, error in failures.items() if isinstance(error, EngineBlocked)]


class NotRecorded(LookupError):
    """A replay run asked for a lookup its snapshot does not hold."""


class BlockAwareEngine:
    """Mixin for a ddgs engine: a refused request raises instead of returning None.

    ddgs returns None for any status but 200, and `DDGS.text` turns that into
    "No results found", so a host that DuckDuckGo blocked after one query looked like a
    query nobody had answered. Mojeek serves its captcha with status 200.
    """

    BLOCK_STATUSES = frozenset({202, 403, 429})
    _CHALLENGE = re.compile(r"captcha|unusual traffic|are you a robot|complete this challenge", re.IGNORECASE)

    def request(self, *args: Any, **kwargs: Any) -> str:
        response = self.http_client.request(*args, **kwargs)
        if response.status_code in self.BLOCK_STATUSES:
            raise EngineBlocked(self.name, response.status_code)
        if response.status_code != 200:
            raise EngineError(f"{self.name} answered HTTP {response.status_code}")
        return response.text

    def extract_results(self, html_text: str) -> list[TextResult]:
        results = super().extract_results(html_text)
        if not results and self._CHALLENGE.search(html_text):
            raise EngineBlocked(self.name, 200, "challenge page")
        return results


@dataclass(frozen=True)
class _ResultLayout:
    items: str
    title: str
    href: str
    body: str


class YahooEngine(BlockAwareEngine, Yahoo):
    """Yahoo with both result layouts it serves; which one depends on the browser fingerprint.

    ddgs 9.16 reads only `div.relsrch` (sent to Chrome). Firefox gets `section.algo-sr`, where
    the `h3` also holds the URL breadcrumb, so the title is read from the link's aria-label.
    Each section leaves a `div` open, so the parser nests the next result inside it: every
    field takes the first match only.
    """

    LAYOUTS = (
        _ResultLayout(
            items="//div[contains(@class, 'relsrch')]",
            title=".//div[contains(@class, 'Title')]//h3//text()",
            href=".//div[contains(@class, 'Title')]//a/@href",
            body=".//div[contains(@class, 'Text')]//text()",
        ),
        _ResultLayout(
            items="//section[contains(concat(' ', normalize-space(@class), ' '), ' algo-sr ')]",
            title="(.//h3//a/@aria-label)[1]",
            href="(.//h3//a/@href)[1]",
            body="(.//div[contains(@class, 'compText')])[1]//text()",
        ),
    )

    def extract_results(self, html_text: str) -> list[TextResult]:
        tree = self.extract_tree(self.pre_process_html(html_text))
        results: list[TextResult] = []
        for layout in self.LAYOUTS:
            for item in tree.xpath(layout.items):
                fields = {
                    key: " ".join("".join(item.xpath(xpath)).split())
                    for key, xpath in (("title", layout.title), ("href", layout.href), ("body", layout.body))
                }
                results.append(TextResult(**fields))
            if results:
                return results
        if self._CHALLENGE.search(html_text):
            raise EngineBlocked(self.name, 200, "challenge page")
        return results


def make_engine(name: str, timeout: float) -> Any:
    """A ddgs text engine that raises `EngineBlocked` instead of answering nothing."""
    if name == "yahoo":
        return YahooEngine(timeout=timeout)
    engine_class = ENGINES["text"][name]
    return type(f"BlockAware{engine_class.__name__}", (BlockAwareEngine, engine_class), {})(timeout=timeout)


class LiveDDGSBackend:
    """Live web search through the ddgs engines, asked one at a time. Non-deterministic by
    nature; record a run (`WEB_SEARCH_CACHE_MODE=record`) to make it replayable.

    ```
    for engine in configured order:
        skip it while it cools down from a block
        blocked        -> cool down, next engine
        failed         -> next engine
        hits on topic  -> answer
        no hits        -> remember that an engine answered, next engine
    some engine answered          -> []          (a real empty answer)
    none answered                 -> pause, ask once more, then SearchUnavailable
    ```

    One engine instance per name, built on first use under a lock, and at most
    `max_concurrent` searches in flight. Eight parallel `web_search` tool calls once froze
    the whole interpreter when every call constructed its own Rust HTTP client at once.
    """

    #: Per-request timeout handed to the engines; the tool adds a hard deadline on top.
    DEFAULT_TIMEOUT_SECONDS = 20
    #: Searches allowed at the same time; engines rate-limit bursts anyway.
    DEFAULT_MAX_CONCURRENT = 2
    MAX_CONCURRENT_ENV = "WEB_SEARCH_MAX_CONCURRENT"
    #: Comma-separated engines tried one at a time, e.g. "yahoo,duckduckgo"; "auto" is `AUTO_ENGINES`.
    BACKENDS_ENV = "WEB_SEARCH_BACKENDS"
    AUTO_ENGINES = ("yahoo", "duckduckgo", "brave", "mojeek")
    #: Seconds between two engine requests from this process; 0 = no pacing.
    MIN_INTERVAL_ENV = "WEB_SEARCH_MIN_INTERVAL_S"
    #: Seconds to wait before asking once more when no engine answered; 0 = no second pass.
    RETRY_AFTER_ENV = "WEB_SEARCH_RETRY_AFTER_S"
    #: Seconds a blocked engine is skipped; asking it again at once only extends the block.
    BLOCK_COOLDOWN_ENV = "WEB_SEARCH_BLOCK_COOLDOWN_S"
    DEFAULT_BLOCK_COOLDOWN_S = 300.0

    def __init__(
        self,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_concurrent: int | None = None,
        engine_factory: Callable[[str, float], Any] = make_engine,
    ) -> None:
        self._timeout = timeout_seconds
        self._backends = self.configured_backends()
        self._min_interval = float(os.getenv(self.MIN_INTERVAL_ENV, "0") or 0)
        self._retry_after = float(os.getenv(self.RETRY_AFTER_ENV, "0") or 0)
        self._cooldown = float(os.getenv(self.BLOCK_COOLDOWN_ENV, "") or self.DEFAULT_BLOCK_COOLDOWN_S)
        self._next_request_at = 0.0
        self._pace_lock = threading.Lock()
        self._factory = engine_factory
        self._engines: dict[str, Any] = {}
        self._engine_lock = threading.Lock()
        self._blocked_until: dict[str, float] = {}
        limit = max_concurrent or int(os.getenv(self.MAX_CONCURRENT_ENV, str(self.DEFAULT_MAX_CONCURRENT)))
        self._gate = threading.BoundedSemaphore(max(1, limit))

    @classmethod
    def configured_backends(cls) -> tuple[str, ...]:
        """The engine list, refused when it names an engine the installed ddgs does not offer.

        ddgs only logs a warning for an unknown name and then searches "auto": after ddgs
        disabled bing and yandex, a run configured with them searched Wikipedia first.
        """
        raw = os.getenv(cls.BACKENDS_ENV, "").strip() or "auto"
        names = cls.AUTO_ENGINES if raw == "auto" else tuple(n.strip() for n in raw.split(",") if n.strip())
        offered = set(ENGINES["text"])
        unknown = [name for name in names if name not in offered]
        if unknown:
            raise ValueError(
                f"{cls.BACKENDS_ENV} names engines ddgs does not offer: {', '.join(unknown)}. "
                f"Available: {', '.join(sorted(offered))}"
            )
        return names

    def _engine(self, name: str) -> Any:
        with self._engine_lock:
            if name not in self._engines:
                self._engines[name] = self._factory(name, self._timeout)
            return self._engines[name]

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        with self._gate:
            try:
                hits = self._first_answer(query)
            except SearchUnavailable:
                if self._retry_after <= 0:
                    raise
                time.sleep(self._retry_after)
                hits = self._first_answer(query)
        results = []
        for hit in hits[:max_results]:
            url = hit.href or ""
            results.append(
                SearchResult(
                    title=hit.title or "",
                    url=url,
                    snippet=hit.body or "",
                    doc_id=doc_id_for(url) if url else None,
                )
            )
        return results

    def _wait_for_turn(self) -> None:
        if self._min_interval <= 0:
            return
        with self._pace_lock:
            now = time.monotonic()
            start = max(now, self._next_request_at)
            self._next_request_at = start + self._min_interval
        time.sleep(start - now)

    def _first_answer(self, query: str) -> list[Any]:
        failures: dict[str, Exception] = {}
        answered = False
        for name in self._backends:
            if time.monotonic() < self._blocked_until.get(name, 0.0):
                failures[name] = EngineBlocked(name, 0, "cooling down from an earlier block")
                continue
            self._wait_for_turn()
            try:
                hits = self._engine(name).search(query) or []
            except EngineBlocked as exc:
                self._blocked_until[name] = time.monotonic() + self._cooldown
                failures[name] = exc
                continue
            except Exception as exc:  # noqa: BLE001 - transport or parse failure: the next engine may answer
                failures[name] = exc
                continue
            answered = True
            hits = [hit for hit in hits if on_topic({"title": hit.title, "body": hit.body, "href": hit.href}, query)]
            if hits:
                return hits
        if answered:
            return []
        raise SearchUnavailable(failures)

    def get_document(self, doc_id: str) -> str | None:
        return None


class LookupCache(Protocol):
    def fetch(self, source: str, key: str, fetcher: Callable[[], Any]) -> Any: ...


class RecordedSearchBackend:
    """Wraps another backend behind a record/replay cache.

    In record mode the first run asks `inner` and keeps the answer; in replay
    every later run is served the same results, so repetitions of a migration
    see the same web and their cost stays comparable.
    """

    SEARCH_SOURCE = "web_search"
    DOCUMENT_SOURCE = "web_document"

    def __init__(self, inner: SearchBackend, cache: LookupCache):
        self._inner = inner
        self._cache = cache

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        key = f"{max_results}|{query}"
        payloads = self._cache.fetch(
            self.SEARCH_SOURCE,
            key,
            lambda: [r.as_payload() for r in self._inner.search(query, max_results)],
        )
        return [
            SearchResult(
                title=p.get("title", ""),
                url=p.get("url", ""),
                snippet=p.get("snippet", ""),
                doc_id=p.get("doc_id"),
            )
            for p in payloads
        ]

    def get_document(self, doc_id: str) -> str | None:
        return fetch_unless_none(self._cache, self.DOCUMENT_SOURCE, doc_id, lambda: self._inner.get_document(doc_id))


class _NothingToRecord(Exception):
    pass


def fetch_unless_none(cache: LookupCache, source: str, key: str, fetcher: Callable[[], Any]) -> Any:
    """`cache.fetch`, except that a None answer is returned without being recorded.

    A page that could not be read once was recorded as None and replayed as unreadable forever.
    """

    def present() -> Any:
        value = fetcher()
        if value is None:
            raise _NothingToRecord
        return value

    try:
        return cache.fetch(source, key, present)
    except _NothingToRecord:
        return None


_active: SearchBackend = LiveDDGSBackend()


def active_backend() -> SearchBackend:
    return _active


def set_search_backend(backend: SearchBackend) -> None:
    global _active
    logger.info("Search backend set to %s", type(backend).__name__)
    _active = backend


@contextmanager
def use_backend(backend: SearchBackend) -> Iterator[SearchBackend]:
    previous = active_backend()
    set_search_backend(backend)
    try:
        yield backend
    finally:
        set_search_backend(previous)
