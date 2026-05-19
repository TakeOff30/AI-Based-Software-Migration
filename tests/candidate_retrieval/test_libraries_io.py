from unittest.mock import MagicMock, patch

import httpx

from candidate_retrieval.services.libraries_io import search_libraries


def _mock_response(payload):
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    return response


@patch("candidate_retrieval.services.libraries_io.httpx.Client")
def test_search_libraries_dedupes_across_keywords(mock_client_cls):
    client = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = client
    client.get.side_effect = [
        _mock_response(
            [
                {"name": "polars", "platform": "Pypi", "package_manager_url": "https://pypi.org/p/polars"},
                {"name": "modin", "platform": "Pypi"},
            ]
        ),
        _mock_response(
            [
                {"name": "polars", "platform": "Pypi"},
                {"name": "vaex", "platform": "Pypi"},
            ]
        ),
    ]

    hits = search_libraries(["dataframe", "csv"], platform="pypi", per_page=5)

    assert len(hits) == 3
    names = {h.name for h in hits}
    assert names == {"polars", "modin", "vaex"}
    assert hits[0].rank == 1
    assert client.get.call_count == 2


@patch("candidate_retrieval.services.libraries_io.httpx.Client")
def test_search_libraries_continues_after_keyword_failure(mock_client_cls):
    client = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = client
    client.get.side_effect = [
        httpx.HTTPError("rate limited"),
        _mock_response([{"name": "polars", "platform": "Pypi"}]),
    ]

    hits = search_libraries(["bad", "dataframe"])

    assert len(hits) == 1
    assert hits[0].name == "polars"


def test_search_libraries_empty_keywords():
    assert search_libraries([]) == []
