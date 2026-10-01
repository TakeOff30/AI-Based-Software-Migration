import logging
import os

import httpx

from candidate_retrieval.ecosystems import Ecosystem
from candidate_retrieval.models import LibrariesIoHit
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

API_URL = "https://libraries.io/api"
SEARCH_URL = f"{API_URL}/search"
SOURCE = "libraries_io"
_PLATFORM_PARAM = {"pypi": "PyPI", "npm": "NPM", "maven": "Maven", "rubygems": "RubyGems"}


def _platform_query(platform: str) -> str:
    return _PLATFORM_PARAM.get(platform.lower(), platform)


def _parse_hit(item: dict, rank: int) -> LibrariesIoHit | None:
    name = item.get("name")
    if not name:
        return None

    platform = str(item.get("platform") or "pypi").lower()
    source_url = (
        item.get("package_manager_url")
        or item.get("homepage")
        or item.get("repository_url")
    )
    return LibrariesIoHit(
        name=str(name),
        platform=platform,
        rank=rank,
        source_url=str(source_url) if source_url else None,
    )


def _fetch_keyword(
    client: httpx.Client,
    keyword: str,
    *,
    platform: str,
    per_page: int,
    api_key: str,
) -> list[LibrariesIoHit]:
    params: dict[str, str | int] = {
        "keywords": keyword,
        "platforms": _platform_query(platform),
        "per_page": per_page,
    }
    if api_key:
        params["api_key"] = api_key

    response = client.get(SEARCH_URL, params=params)
    response.raise_for_status()
    payload = response.json()

    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("results") or payload.get("projects") or []
    else:
        items = []

    hits: list[LibrariesIoHit] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        hit = _parse_hit(item, rank=index + 1)
        if hit is not None:
            hits.append(hit)
    return hits


def search_libraries(
    keywords: list[str],
    *,
    platform: str = "pypi",
    per_page: int = 10,
) -> list[LibrariesIoHit]:
    if not keywords:
        logger.info("Libraries.io search skipped: no keywords")
        return []

    api_key = os.getenv("LIBRARIES_IO_API_KEY", "")
    merged: list[LibrariesIoHit] = []
    seen: set[str] = set()

    logger.info(
        "Libraries.io search: keywords=%d platform=%s",
        len(keywords),
        platform,
    )

    with httpx.Client(timeout=15.0) as client:
        for keyword in keywords:
            try:
                hits = _fetch_keyword(
                    client,
                    keyword,
                    platform=platform,
                    per_page=per_page,
                    api_key=api_key,
                )
            except Exception as exc:
                logger.error(
                    "Libraries.io search failed for keyword=%r: %s",
                    keyword,
                    exc,
                )
                continue

            for hit in hits:
                key = hit.name.lower()
                if key in seen:
                    continue
                seen.add(key)
                merged.append(hit)

    logger.info("Libraries.io search complete: %d unique hits", len(merged))
    return merged


class LibrariesIoService:
    """A project's own keywords, and the projects sharing each one, via the snapshot store."""

    def __init__(
        self,
        ecosystem: Ecosystem,
        store: SnapshotStore,
        *,
        api_key: str | None = None,
        per_page: int = 10,
        timeout: float = 15.0,
    ):
        self._ecosystem = ecosystem
        self._store = store
        self._api_key = os.getenv("LIBRARIES_IO_API_KEY", "") if api_key is None else api_key
        self._per_page = per_page
        self._timeout = timeout

    @property
    def _platform(self) -> str:
        return self._ecosystem.libraries_io_platform

    def keywords(self, name: str) -> list[str]:
        def fetch() -> list[str]:
            params = {"api_key": self._api_key} if self._api_key else {}
            # Names are case-insensitive there: `pyyaml` redirects to `PyYAML`.
            with httpx.Client(timeout=self._timeout, follow_redirects=True) as client:
                response = client.get(f"{API_URL}/{self._platform}/{name}", params=params)
                if response.status_code == 404:
                    return []
                response.raise_for_status()
                return [str(keyword) for keyword in response.json().get("keywords") or []]

        return self._store.fetch(SOURCE, f"project/{self._platform}/{name}", fetch)

    def search(self, keyword: str) -> list[LibrariesIoHit]:
        def fetch() -> list[dict]:
            if not self._api_key:
                raise RuntimeError("Libraries.io search needs LIBRARIES_IO_API_KEY")
            with httpx.Client(timeout=self._timeout) as client:
                hits = _fetch_keyword(
                    client,
                    keyword,
                    platform=self._platform,
                    per_page=self._per_page,
                    api_key=self._api_key,
                )
            return [hit.model_dump() for hit in hits]

        key = f"search/{self._platform}/{keyword}?per_page={self._per_page}"
        return [LibrariesIoHit(**hit) for hit in self._store.fetch(SOURCE, key, fetch)]
