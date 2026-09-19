import logging
import os

import httpx

from candidate_retrieval.models import LibrariesIoHit

logger = logging.getLogger(__name__)

SEARCH_URL = "https://libraries.io/api/search"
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
