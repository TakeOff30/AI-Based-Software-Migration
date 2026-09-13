import json
from pathlib import Path

import pytest

from candidate_retrieval.snapshot.bm25 import BM25Index, tokenize
from candidate_retrieval.snapshot.corpus import (
    CorpusBuilder,
    CorpusSearchBackend,
    CorpusWriter,
    Document,
    FrozenCorpus,
    doc_id_for,
)

DOCS = [
    Document(
        doc_id="d-polars",
        url="https://polars.rs",
        title="Polars",
        text="Polars is a fast DataFrame library, an alternative to pandas.",
        origin="anchored",
        anchor_lib="polars",
    ),
    Document(
        doc_id="d-pandas",
        url="https://pandas.pydata.org",
        title="pandas",
        text="pandas is a DataFrame library for Python data analysis.",
        origin="anchored",
        anchor_lib="pandas",
    ),
    Document(
        doc_id="d-flask",
        url="https://flask.palletsprojects.com",
        title="Flask",
        text="Flask is a web framework. Nothing about tables here.",
        origin="negative",
        anchor_lib="flask",
    ),
]


@pytest.fixture
def corpus_dir(tmp_path: Path) -> Path:
    target = tmp_path / "pypi"
    writer = CorpusWriter(target, snapshot_id="2026-09-13", ecosystem="pypi")
    for document in DOCS:
        writer.add(document)
    writer.close()
    return target


class TestTokenizer:
    def test_is_case_and_punctuation_insensitive(self):
        assert tokenize("Polars, the DataFrame-library!") == [
            "polars",
            "the",
            "dataframe",
            "library",
        ]

    def test_drops_single_characters_that_carry_no_signal(self):
        assert tokenize("a fast b library") == ["fast", "library"]


class TestBM25Determinism:
    def test_same_query_gives_the_same_order_every_time(self):
        index = BM25Index.build([(d.doc_id, f"{d.title} {d.text}") for d in DOCS])

        runs = [index.search("dataframe alternative to pandas", k=3) for _ in range(5)]

        assert all(run == runs[0] for run in runs)

    def test_ranks_the_relevant_document_first(self):
        index = BM25Index.build([(d.doc_id, f"{d.title} {d.text}") for d in DOCS])

        assert index.search("polars dataframe alternative", k=1) == ["d-polars"]

    def test_ties_break_on_doc_id_not_insertion_order(self):
        index = BM25Index.build([("z-doc", "same words here"), ("a-doc", "same words here")])

        assert index.search("same words here", k=2) == ["a-doc", "z-doc"]

    def test_survives_serialisation(self, tmp_path):
        index = BM25Index.build([(d.doc_id, f"{d.title} {d.text}") for d in DOCS])
        path = tmp_path / "bm25"
        index.save(path)

        assert BM25Index.load(path).search("dataframe library", k=3) == index.search(
            "dataframe library", k=3
        )

    def test_unknown_terms_return_nothing_rather_than_everything(self):
        index = BM25Index.build([(d.doc_id, d.text) for d in DOCS])

        assert index.search("kubernetes helm chart", k=5) == []


class TestDocId:
    def test_is_stable_for_the_same_page(self):
        assert doc_id_for("https://Polars.rs/guide/") == doc_id_for("https://polars.rs/guide")

    def test_ignores_fragments_but_not_queries(self):
        assert doc_id_for("https://x.dev/a#top") == doc_id_for("https://x.dev/a")
        assert doc_id_for("https://x.dev/a?v=2") != doc_id_for("https://x.dev/a")

    def test_differs_between_pages(self):
        assert doc_id_for("https://a.dev") != doc_id_for("https://b.dev")


class TestCorpusWriter:
    def test_writes_documents_index_and_meta(self, corpus_dir: Path):
        assert (corpus_dir / "docs.jsonl").exists()
        assert (corpus_dir / "bm25").is_dir()

        meta = json.loads((corpus_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta["ecosystem"] == "pypi"
        assert meta["snapshot_id"] == "2026-09-13"
        assert meta["n_docs"] == 3
        assert len(meta["docs_sha256"]) == 64

    def test_the_same_url_is_never_stored_twice(self, tmp_path: Path):
        writer = CorpusWriter(tmp_path / "c", snapshot_id="s", ecosystem="pypi")
        writer.add(DOCS[0])
        added_again = writer.add(Document(**{**DOCS[0].__dict__, "title": "Polars again"}))
        writer.close()

        assert added_again is False
        assert FrozenCorpus.open(tmp_path / "c").size == 1

    def test_records_the_queries_that_built_it(self, tmp_path: Path):
        writer = CorpusWriter(tmp_path / "c", snapshot_id="s", ecosystem="pypi")
        writer.add(DOCS[0])
        writer.record_query("pandas alternatives", [DOCS[0].doc_id])
        writer.close()

        lines = (tmp_path / "c" / "queries.jsonl").read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[0]) == {
            "query": "pandas alternatives",
            "doc_ids": ["d-polars"],
        }


class TestCorpusBuilder:
    def build(self, tmp_path, results, pages):
        from tools.search_backend import SearchResult

        class Backend:
            def search(self, query, max_results):
                return [SearchResult(**r) for r in results[:max_results]]

            def get_document(self, doc_id):
                return None

        writer = CorpusWriter(tmp_path / "c", snapshot_id="s", ecosystem="pypi")
        builder = CorpusBuilder(
            writer,
            search_backend=Backend(),
            fetch_page=lambda url: pages.get(url),
            results_per_query=5,
        )
        return writer, builder

    def test_stores_each_scraped_hit_and_links_it_to_the_query(self, tmp_path: Path):
        writer, builder = self.build(
            tmp_path,
            results=[{"title": "Polars", "url": "https://polars.rs", "snippet": "s"}],
            pages={"https://polars.rs": "Polars is a DataFrame library"},
        )

        doc_ids = builder.harvest("pandas alternatives", origin="negative")
        writer.close()

        corpus = FrozenCorpus.open(tmp_path / "c")
        assert doc_ids == [doc_id_for("https://polars.rs")]
        stored = corpus.document(doc_ids[0])
        assert stored.origin == "negative"
        assert stored.query == "pandas alternatives"
        assert stored.text == "Polars is a DataFrame library"

    def test_pages_that_cannot_be_scraped_are_skipped_not_stored_empty(self, tmp_path: Path):
        writer, builder = self.build(
            tmp_path,
            results=[
                {"title": "Good", "url": "https://good.dev", "snippet": "s"},
                {"title": "Dead", "url": "https://dead.dev", "snippet": "s"},
            ],
            pages={"https://good.dev": "content"},
        )

        doc_ids = builder.harvest("q", origin="anchored", anchor_lib="polars")
        writer.close()

        assert doc_ids == [doc_id_for("https://good.dev")]
        assert FrozenCorpus.open(tmp_path / "c").size == 1

    def test_a_page_found_by_two_queries_is_stored_once_but_cited_by_both(self, tmp_path: Path):
        writer, builder = self.build(
            tmp_path,
            results=[{"title": "Polars", "url": "https://polars.rs", "snippet": "s"}],
            pages={"https://polars.rs": "content"},
        )

        first = builder.harvest("query one", origin="anchored")
        second = builder.harvest("query two", origin="anchored")
        writer.close()

        assert first == second
        assert FrozenCorpus.open(tmp_path / "c").size == 1
        queries = (tmp_path / "c" / "queries.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(queries) == 2


class TestFrozenCorpus:
    def test_round_trips_documents(self, corpus_dir: Path):
        corpus = FrozenCorpus.open(corpus_dir)

        assert corpus.size == 3
        assert corpus.document("d-polars").url == "https://polars.rs"
        assert corpus.document("d-polars").origin == "anchored"
        assert corpus.document("missing") is None

    def test_exposes_a_corpus_id_for_the_manifest(self, corpus_dir: Path):
        assert FrozenCorpus.open(corpus_dir).corpus_id == "pypi/2026-09-13"


class TestCorpusSearchBackend:
    def test_returns_doc_ids_so_results_can_be_cited(self, corpus_dir: Path):
        backend = CorpusSearchBackend(FrozenCorpus.open(corpus_dir))

        results = backend.search("dataframe alternative to pandas", max_results=2)

        assert len(results) == 2
        assert all(result.doc_id for result in results)
        assert results[0].url.startswith("https://")

    def test_truncates_snippets_to_the_configured_budget(self, corpus_dir: Path):
        long_doc = Document(
            doc_id="d-long",
            url="https://long.dev",
            title="Long",
            text=" ".join(f"word{i}" for i in range(1000)),
            origin="anchored",
        )
        writer = CorpusWriter(corpus_dir.parent / "long", snapshot_id="s", ecosystem="pypi")
        writer.add(long_doc)
        writer.close()

        backend = CorpusSearchBackend(
            FrozenCorpus.open(corpus_dir.parent / "long"), snippet_tokens=10
        )

        snippet = backend.search("word1", max_results=1)[0].snippet
        assert len(snippet.split()) == 10

    def test_get_document_returns_the_untruncated_text(self, corpus_dir: Path):
        backend = CorpusSearchBackend(FrozenCorpus.open(corpus_dir))

        assert backend.get_document("d-polars") == DOCS[0].text
        assert backend.get_document("nope") is None

    def test_repeated_searches_are_byte_identical(self, corpus_dir: Path):
        backend = CorpusSearchBackend(FrozenCorpus.open(corpus_dir))

        first = backend.search("dataframe library", max_results=3)
        second = backend.search("dataframe library", max_results=3)

        assert first == second

    def test_never_touches_the_network(self, corpus_dir: Path, monkeypatch):
        def explode(*args, **kwargs):
            raise AssertionError("replay mode must not perform HTTP")

        monkeypatch.setattr("httpx.Client", explode)
        monkeypatch.setattr("httpx.get", explode)

        backend = CorpusSearchBackend(FrozenCorpus.open(corpus_dir))
        assert backend.search("dataframe", max_results=3)
