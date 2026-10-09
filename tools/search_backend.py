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

from ddgs import DDGS
from ddgs.engines import ENGINES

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


class LiveDDGSBackend:
    """Live web search through the ddgs metasearch library. Non-deterministic by nature;
    record a run (`WEB_SEARCH_CACHE_MODE=record`) to make it replayable.

    One `DDGS` client per backend, built on first use under a lock, and at most
    `max_concurrent` searches in flight. Eight parallel `web_search` tool calls
    once froze the whole interpreter: every call constructed its own client (a
    Rust HTTP client behind a lazily imported class) at the same moment, and
    the timed waits of the calling threads never returned.
    """

    #: Per-request timeout handed to the library; the tool adds a hard deadline on top.
    DEFAULT_TIMEOUT_SECONDS = 20
    #: Searches allowed at the same time; DuckDuckGo rate-limits bursts anyway.
    DEFAULT_MAX_CONCURRENT = 2
    MAX_CONCURRENT_ENV = "WEB_SEARCH_MAX_CONCURRENT"
    #: Comma-separated engines tried one at a time, e.g. "yahoo,duckduckgo". "auto" lets the
    #: library pick: Wikipedia first, then engines at random. Engines that rate-limit the host
    #: answer "No results found", so a long run can need an explicit list.
    BACKENDS_ENV = "WEB_SEARCH_BACKENDS"
    #: Seconds between two engine requests from this process; 0 = no pacing. Engines
    #: block a host that sends a burst and keep answering at one query every few seconds.
    MIN_INTERVAL_ENV = "WEB_SEARCH_MIN_INTERVAL_S"
    #: Seconds to wait before asking every engine once more when all of them failed; 0 = no
    #: second pass. Engines refuse queries in bursts and answer the same query a minute later.
    RETRY_AFTER_ENV = "WEB_SEARCH_RETRY_AFTER_S"

    def __init__(
        self, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS, max_concurrent: int | None = None
    ) -> None:
        self._timeout = timeout_seconds
        self._backends = self.configured_backends()
        self._min_interval = float(os.getenv(self.MIN_INTERVAL_ENV, "0") or 0)
        self._retry_after = float(os.getenv(self.RETRY_AFTER_ENV, "0") or 0)
        self._next_request_at = 0.0
        self._pace_lock = threading.Lock()
        self._client: Any = None
        self._client_lock = threading.Lock()
        limit = max_concurrent or int(os.getenv(self.MAX_CONCURRENT_ENV, str(self.DEFAULT_MAX_CONCURRENT)))
        self._gate = threading.BoundedSemaphore(max(1, limit))

    @classmethod
    def configured_backends(cls) -> str:
        """The engine list, refused when it names an engine the installed ddgs does not offer.

        ddgs only logs a warning for an unknown name and then searches "auto": after ddgs
        disabled bing and yandex, a run configured with them searched Wikipedia first.
        """
        backends = os.getenv(cls.BACKENDS_ENV, "").strip() or "auto"
        offered = set(ENGINES["text"])
        unknown = [name for name in (n.strip() for n in backends.split(",")) if name not in offered | {"auto"}]
        if unknown:
            raise ValueError(
                f"{cls.BACKENDS_ENV} names engines ddgs does not offer: {', '.join(unknown)}. "
                f"Available: {', '.join(sorted(offered))}"
            )
        return backends

    def _shared_client(self) -> Any:
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = DDGS(timeout=self._timeout)
        return self._client

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        with self._gate:
            try:
                hits = self._first_answer(query, max_results)
            except Exception:
                if self._retry_after <= 0:
                    raise
                time.sleep(self._retry_after)
                hits = self._first_answer(query, max_results)
        results = []
        for hit in hits:
            url = hit.get("href", "")
            results.append(
                SearchResult(
                    title=hit.get("title", ""),
                    url=url,
                    snippet=hit.get("body", ""),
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

    def _first_answer(self, query: str, max_results: int) -> list[dict[str, Any]]:
        """Ask the engines one at a time, in the configured order.

        Handing ddgs the whole list makes it query two engines at once and return as soon
        as one fails, which drops a slower engine's answer.
        """
        error: Exception | None = None
        for engine in self._backends.split(","):
            self._wait_for_turn()
            try:
                hits = list(self._shared_client().text(query, max_results=max_results, backend=engine.strip()))
            except Exception as exc:  # noqa: BLE001 - next engine; the last error is raised below
                error = exc
                continue
            hits = [hit for hit in hits if on_topic(hit, query)]
            if hits:
                return hits
        if error is not None:
            raise error
        return []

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
        return self._cache.fetch(
            self.DOCUMENT_SOURCE, doc_id, lambda: self._inner.get_document(doc_id)
        )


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
