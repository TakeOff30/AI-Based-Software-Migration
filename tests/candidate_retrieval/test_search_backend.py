from unittest.mock import patch

import pytest

from tools import knowledge
from tools.search_backend import (
    LiveDDGSBackend,
    SearchResult,
    active_backend,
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
    def test_maps_ddgs_hits_onto_search_results(self):
        hits = [{"title": "Polars", "href": "https://polars.rs", "body": "DataFrames"}]
        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.__enter__.return_value.text.return_value = hits

            results = LiveDDGSBackend().search("pandas alternatives", max_results=5)

        assert results == [
            SearchResult(title="Polars", url="https://polars.rs", snippet="DataFrames")
        ]

    def test_tolerates_missing_fields(self):
        with patch("tools.search_backend.DDGS") as ddgs_cls:
            ddgs_cls.return_value.__enter__.return_value.text.return_value = [{}]

            assert LiveDDGSBackend().search("q", max_results=1) == [
                SearchResult(title="", url="", snippet="")
            ]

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
