"""Deterministic BM25 retrieval over a frozen document set.

Thin wrapper over `bm25s`. It adds the two things this pipeline needs on top of
scoring: doc ids as the retrieval unit, so a result can be cited, and an explicit
tie-break on `(-score, doc_id)` so two runs on the same corpus return the same
order rather than whatever the underlying top-k happened to produce.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import bm25s
from bm25s.tokenization import tokenize as _bm25s_tokenize

logger = logging.getLogger(__name__)

DOC_IDS_FILE = "doc_ids.json"


def tokenize(text: str) -> list[str]:
    """The tokenizer used for both indexing and querying.

    Underscores survive, which matters here: `read_csv` stays one term instead of
    splitting into two common words.
    """
    tokenized = _bm25s_tokenize(
        [text], stopwords=None, return_ids=False, show_progress=False
    )
    return list(tokenized[0]) if tokenized else []


class BM25Index:
    def __init__(self, retriever: bm25s.BM25, doc_ids: list[str]):
        self._retriever = retriever
        self._doc_ids = doc_ids

    @classmethod
    def build(cls, documents: list[tuple[str, str]]) -> "BM25Index":
        doc_ids = [doc_id for doc_id, _ in documents]
        texts = [text for _, text in documents]

        retriever = bm25s.BM25()
        retriever.index(
            _bm25s_tokenize(texts or [""], stopwords=None, show_progress=False),
            show_progress=False,
        )
        return cls(retriever, doc_ids)

    def search(self, query: str, k: int) -> list[str]:
        """Top-`k` doc ids, highest score first; ties broken on doc id."""
        if not self._doc_ids or k <= 0:
            return []

        results, scores = self._retriever.retrieve(
            _bm25s_tokenize([query], stopwords=None, show_progress=False),
            k=min(k, len(self._doc_ids)),
            show_progress=False,
        )

        scored = [
            (float(score), self._doc_ids[int(index)])
            for index, score in zip(results[0], scores[0])
            # A zero score means no query term occurs in the document: returning it
            # would pad the result with noise the agent has to read past.
            if float(score) > 0.0
        ]
        return [doc_id for _, doc_id in sorted(scored, key=lambda pair: (-pair[0], pair[1]))]

    def save(self, directory: Path | str) -> Path:
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        self._retriever.save(str(target), show_progress=False)
        (target / DOC_IDS_FILE).write_text(json.dumps(self._doc_ids), encoding="utf-8")
        return target

    @classmethod
    def load(cls, directory: Path | str) -> "BM25Index":
        source = Path(directory)
        doc_ids = json.loads((source / DOC_IDS_FILE).read_text(encoding="utf-8"))
        return cls(bm25s.BM25.load(str(source), show_progress=False), doc_ids)
