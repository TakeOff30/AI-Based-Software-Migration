"""A frozen set of web pages the agents search instead of a live engine.

Built once per (ecosystem, snapshot) from three sources — pages anchored to every
library in the task set, pages pooled from live agent rollouts, and hard negatives
from decomposed queries — then never changed. The agents keep calling `web_search`;
only the backend behind it differs, so a replay run is reproducible and every cited
`doc_id` resolves to text a reader can check.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from candidate_retrieval.snapshot.bm25 import BM25Index
from tools.search_backend import SearchResult

logger = logging.getLogger(__name__)

DEFAULT_SNIPPET_TOKENS = 512
DEFAULT_SEARCH_K = 5
DEFAULT_ROLLOUTS = 5
DEFAULT_RESULTS_PER_QUERY = 5

#: Why a page is in the corpus. `anchored` pages guarantee every gold target is
#: reachable, so a miss is the agent's failure and not the corpus's.
ORIGINS = ("anchored", "rollout", "negative")


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, parts.query, "")
    )


def doc_id_for(url: str) -> str:
    return hashlib.sha256(canonical_url(url).encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class Document:
    doc_id: str
    url: str
    title: str
    text: str
    origin: str
    anchor_lib: str | None = None
    query: str | None = None
    fetched_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @classmethod
    def from_page(
        cls,
        *,
        url: str,
        title: str,
        text: str,
        origin: str,
        anchor_lib: str | None = None,
        query: str | None = None,
    ) -> "Document":
        if origin not in ORIGINS:
            raise ValueError(f"origin must be one of {ORIGINS}, got {origin!r}")
        return cls(
            doc_id=doc_id_for(url),
            url=url,
            title=title,
            text=text,
            origin=origin,
            anchor_lib=anchor_lib,
            query=query,
        )

    def indexable_text(self) -> str:
        return f"{self.title} {self.text}"


class CorpusWriter:
    """Accumulates documents, then freezes them with an index and a manifest."""

    def __init__(self, directory: Path | str, *, snapshot_id: str, ecosystem: str):
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._snapshot_id = snapshot_id
        self._ecosystem = ecosystem
        self._documents: dict[str, Document] = {}
        self._queries: list[tuple[str, list[str]]] = []

    def add(self, document: Document) -> bool:
        """Store `document`; returns False when its URL is already present."""
        if document.doc_id in self._documents:
            return False
        self._documents[document.doc_id] = document
        return True

    def record_query(self, query: str, doc_ids: list[str]) -> None:
        self._queries.append((query, list(doc_ids)))

    def close(self) -> Path:
        documents = [self._documents[key] for key in sorted(self._documents)]

        docs_path = self._dir / "docs.jsonl"
        docs_path.write_text(
            "".join(
                json.dumps(asdict(document), ensure_ascii=False, sort_keys=True) + "\n"
                for document in documents
            ),
            encoding="utf-8",
        )

        BM25Index.build(
            [(document.doc_id, document.indexable_text()) for document in documents]
        ).save(self._dir / "bm25")

        (self._dir / "queries.jsonl").write_text(
            "".join(
                json.dumps({"query": query, "doc_ids": doc_ids}, ensure_ascii=False) + "\n"
                for query, doc_ids in self._queries
            ),
            encoding="utf-8",
        )

        (self._dir / "meta.json").write_text(
            json.dumps(
                {
                    "snapshot_id": self._snapshot_id,
                    "ecosystem": self._ecosystem,
                    "built_at": datetime.now(timezone.utc).isoformat(),
                    "n_docs": len(documents),
                    "n_queries": len(self._queries),
                    "docs_sha256": hashlib.sha256(docs_path.read_bytes()).hexdigest(),
                    "rollouts": DEFAULT_ROLLOUTS,
                    "results_per_query": DEFAULT_RESULTS_PER_QUERY,
                    "search_k": DEFAULT_SEARCH_K,
                    "snippet_tokens": DEFAULT_SNIPPET_TOKENS,
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        logger.info("Froze corpus of %d documents at %s", len(documents), self._dir)
        return self._dir


class CorpusBuilder:
    """Fills a `CorpusWriter` by searching and scraping.

    The page fetcher is injected so corpus building is testable without network,
    and so the same builder can pool pages from a live search engine or from
    agent rollouts already recorded elsewhere.
    """

    def __init__(
        self,
        writer: CorpusWriter,
        *,
        search_backend,
        fetch_page,
        results_per_query: int = DEFAULT_RESULTS_PER_QUERY,
    ):
        self._writer = writer
        self._backend = search_backend
        self._fetch_page = fetch_page
        self._results_per_query = results_per_query

    def harvest(
        self,
        query: str,
        *,
        origin: str,
        anchor_lib: str | None = None,
    ) -> list[str]:
        """Search, scrape each hit, store it, and return the doc ids for `query`."""
        doc_ids: list[str] = []
        for result in self._backend.search(query, self._results_per_query):
            text = self._fetch_page(result.url)
            if not text:
                logger.debug("Skipping unfetchable page %s", result.url)
                continue

            document = Document.from_page(
                url=result.url,
                title=result.title,
                text=text,
                origin=origin,
                anchor_lib=anchor_lib,
                query=query,
            )
            self._writer.add(document)
            doc_ids.append(document.doc_id)

        self._writer.record_query(query, doc_ids)
        return doc_ids


class FrozenCorpus:
    """Read-only view over a corpus directory."""

    def __init__(self, *, directory: Path, documents: dict[str, Document], index: BM25Index, meta: dict):
        self._dir = directory
        self._documents = documents
        self._index = index
        self._meta = meta

    @classmethod
    def open(cls, directory: Path | str) -> "FrozenCorpus":
        path = Path(directory)
        documents = {}
        for line in (path / "docs.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                document = Document(**json.loads(line))
                documents[document.doc_id] = document

        return cls(
            directory=path,
            documents=documents,
            index=BM25Index.load(path / "bm25"),
            meta=json.loads((path / "meta.json").read_text(encoding="utf-8")),
        )

    @property
    def size(self) -> int:
        return len(self._documents)

    @property
    def meta(self) -> dict:
        return dict(self._meta)

    @property
    def corpus_id(self) -> str:
        return f"{self._meta['ecosystem']}/{self._meta['snapshot_id']}"

    @property
    def doc_ids(self) -> set[str]:
        """Every citable id; a candidate citing anything else is dropped."""
        return set(self._documents)

    def document(self, doc_id: str) -> Document | None:
        return self._documents.get(doc_id)

    def search(self, query: str, k: int) -> list[Document]:
        return [
            self._documents[doc_id]
            for doc_id in self._index.search(query, k)
            if doc_id in self._documents
        ]


class CorpusSearchBackend:
    """`SearchBackend` over a frozen corpus. Performs no I/O beyond the corpus."""

    def __init__(
        self,
        corpus: FrozenCorpus,
        *,
        snippet_tokens: int = DEFAULT_SNIPPET_TOKENS,
    ):
        self._corpus = corpus
        self._snippet_tokens = snippet_tokens

    @property
    def corpus(self) -> FrozenCorpus:
        return self._corpus

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        return [
            SearchResult(
                title=document.title,
                url=document.url,
                snippet=" ".join(document.text.split()[: self._snippet_tokens]),
                doc_id=document.doc_id,
            )
            for document in self._corpus.search(query, max_results)
        ]

    def get_document(self, doc_id: str) -> str | None:
        document = self._corpus.document(doc_id)
        return document.text if document else None
