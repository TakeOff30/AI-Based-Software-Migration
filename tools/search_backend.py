"""Pluggable backend for the `web_search` tool.

The agents always call the same tool. What changes between a discovery run and a
reproducible one is the object behind it: the live search engine, or a frozen
corpus. Keeping the seam here lets `tools.knowledge` depend on the abstraction
while corpus building stays in `candidate_retrieval`.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, Protocol

from ddgs import DDGS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    #: Stable identifier of the backing document; only frozen corpora have one,
    #: and it is what candidates cite as evidence.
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
    """DuckDuckGo. Non-deterministic by nature; use only for discovery."""

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        with DDGS() as ddgs:
            hits = list(ddgs.text(query, max_results=max_results))
        return [
            SearchResult(
                title=hit.get("title", ""),
                url=hit.get("href", ""),
                snippet=hit.get("body", ""),
            )
            for hit in hits
        ]

    def get_document(self, doc_id: str) -> str | None:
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
