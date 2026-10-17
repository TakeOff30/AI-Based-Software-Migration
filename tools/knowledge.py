from dataclasses import dataclass
from typing import Any, Callable, Protocol

import os
import re
import httpx
import primp
from bs4 import BeautifulSoup
from tools.page_text import meta_refresh_target, raw_source_url, readable_text
from tools.search_backend import (
    NotRecorded,
    SearchUnavailable,
    active_backend,
    canonical_url,
    fetch_unless_none,
)
from utils.agent_utils import tool_guard


class LookupCache(Protocol):
    """Record/replay seam; `candidate_retrieval.snapshot.SnapshotStore` satisfies it."""

    def fetch(self, source: str, key: str, fetcher: Callable[[], Any]) -> Any: ...


from utils.deadline import DeadlineExceeded, call_with_deadline

LOOKUP_TIMEOUT_ENV = "LOOKUP_TIMEOUT_SECONDS"
DEFAULT_LOOKUP_TIMEOUT_SECONDS = 45.0


def lookup_timeout_seconds() -> float:
    """Hard deadline for one external lookup made by an agent tool."""
    return float(os.environ.get(LOOKUP_TIMEOUT_ENV) or DEFAULT_LOOKUP_TIMEOUT_SECONDS)

@dataclass(frozen=True)
class KnowledgeConfig:
    ecosystem: str = "pypi"
    cache: LookupCache | None = None


_config = KnowledgeConfig()


def configure(*, ecosystem: str = "pypi", cache: LookupCache | None = None) -> None:
    """Set the ecosystem `fetch_changelog` serves and an optional lookup cache.

    A reproducible run routes every network read through `cache`, so two
    repetitions read the same registry page and the same changelog text.
    """
    global _config
    _config = KnowledgeConfig(ecosystem=ecosystem, cache=cache)


def _cached(source: str, key: str, fetcher: Callable[[], Any]) -> Any:
    if _config.cache is None:
        return fetcher()
    return _config.cache.fetch(source, key, fetcher)

_CHANGELOG_SOURCE = "pypi_metadata"
_CHANGELOG_PAGE_SOURCE = "changelog_page"
_WEB_PAGE_SOURCE = "web_page"

#: Lines of page text one read returns. A whole GitHub changelog page was 20k tokens.
PAGE_WINDOW_LINES = 150


# Keys to look for in PyPI project_urls when searching for a changelog.
_CHANGELOG_URL_KEYS = [
    "Changelog",
    "Change log",
    "Changes",
    "Release notes",
    "Release Notes",
    "What's New",
    "History",
    "News",
]


@tool_guard
def fetch_changelog(
    package_name: str,
    from_version: str,
    to_version: str,
) -> dict:
    """
    Fetch changelog metadata for a Python package between two versions
    from PyPI. Returns the changelog URL and raw content when available.

    The raw content is intentionally unprocessed — pass it to the LLM to
    extract relevant breaking changes for the specific version range.

    Args:
        package_name: The PyPI package name (e.g. 'pandas', 'django').
        from_version: The old version string (e.g. '4.2.0').
        to_version: The new version string (e.g. '5.0.0').

    Returns:
        {
          "status": "success",
          "package": "django",
          "from_version": "4.2.0",
          "to_version": "5.0.0",
          "changelog_url": "https://docs.djangoproject.com/en/5.0/releases/",
          "changelog_content": "... raw text ...",
          "content_available": true
        }
    """
    if _config.ecosystem != "pypi":
        return {
            "status": "success",
            "package": package_name,
            "from_version": from_version,
            "to_version": to_version,
            "changelog_url": None,
            "changelog_content": None,
            "content_available": False,
            "note": (
                f"Changelog lookup is not available for the {_config.ecosystem} ecosystem; "
                "use web_search for release notes."
            ),
        }

    pypi_url = f"https://pypi.org/pypi/{package_name}/json"

    def fetch_metadata() -> dict:
        response = httpx.get(pypi_url, follow_redirects=True, timeout=10.0)
        response.raise_for_status()
        return response.json()

    try:
        data = _cached(_CHANGELOG_SOURCE, package_name, fetch_metadata)
    except Exception as e:
        return {
            "status": "error",
            "message": f"Failed to fetch PyPI metadata for {package_name}: {e}",
        }

    info = data.get("info", {})
    project_urls: dict = info.get("project_urls") or {}

    changelog_url = _find_changelog_url(project_urls)

    if not changelog_url:
        return {
            "status": "success",
            "package": package_name,
            "from_version": from_version,
            "to_version": to_version,
            "changelog_url": None,
            "changelog_content": None,
            "content_available": False,
        }

    changelog_content = _cached(
        _CHANGELOG_PAGE_SOURCE, changelog_url, lambda: _fetch_page_text(changelog_url)
    )

    return {
        "status": "success",
        "package": package_name,
        "from_version": from_version,
        "to_version": to_version,
        "changelog_url": changelog_url,
        "changelog_content": changelog_content,
        "content_available": changelog_content is not None,
    }


_RELEASE_SOURCE = "pypi_release"


def fetch_release_docs(package_name: str, version: str) -> dict[str, Any]:
    """README (`description`) and project links of one release, from PyPI's versioned JSON.

    The unversioned `/pypi/<name>/json` describes the newest release: any-llm-sdk 1.37.0 when
    the project pins 1.12.1. Raises when PyPI cannot be read, so a failure is never recorded.
    """

    def fetch() -> dict[str, Any]:
        response = httpx.get(f"https://pypi.org/pypi/{package_name}/{version}/json", follow_redirects=True, timeout=10.0)
        response.raise_for_status()
        info = response.json().get("info") or {}
        return {
            "version": info.get("version") or version,
            "summary": info.get("summary") or "",
            "description": info.get("description") or "",
            "description_content_type": info.get("description_content_type") or "",
            "project_urls": info.get("project_urls") or {},
        }

    return _cached(_RELEASE_SOURCE, f"{package_name}@{version}", fetch)


_NOT_DOCUMENTATION = re.compile(r"issue|bug|tracker|fund|sponsor|donat|chat|discord|slack|twitter|forum", re.IGNORECASE)


def release_doc_urls(package_name: str, version: str, project_urls: dict[str, str]) -> list[str]:
    """The release's PyPI page, then its documentation, home and repository links, without repeats."""
    links = [url for label, url in project_urls.items() if not _NOT_DOCUMENTATION.search(label)]
    urls = [f"https://pypi.org/project/{package_name}/{version}/", *links]
    return list(dict.fromkeys(url for url in urls if isinstance(url, str) and url.startswith("http")))


@tool_guard
def web_search(query: str, max_results: int = 5) -> dict:
    """
    Search the web for information about API changes, deprecations, and
    migration patterns. Use this when fetch_changelog does not provide enough
    detail about a specific breaking change.

    Good queries combine the package name, old API name, and migration
    keywords. Examples:
      - 'pandas DataFrame.append removed replacement 2.0'
      - 'django 4 to 5 migration breaking changes'
      - 'numpy matrix deprecated replacement'

    Args:
        query: Search query string.
        max_results: Maximum number of results to return. Default 5.

    Returns ``status`` ``success`` (possibly with no results), ``unavailable`` (every engine
    blocked this host or failed to answer), ``timeout``, ``not_recorded`` (a replay run's
    snapshot lacks the query) or ``error``:
        {
          "status": "success",
          "results": [
            {
              "title": "...",
              "url": "...",
              "snippet": "...",
              "doc_id": "3f9a..."   # only when the backend is a frozen corpus
            },
            ...
          ],
          "total": 5
        }
    """
    try:
        backend = active_backend()
        results = call_with_deadline(
            lambda: backend.search(query, max_results), seconds=lookup_timeout_seconds()
        )
    except DeadlineExceeded:
        return {
            "status": "timeout",
            "message": f"Search timed out after {lookup_timeout_seconds():.0f}s; proceed without it.",
        }
    except SearchUnavailable as e:
        return {"status": "unavailable", "message": f"No search engine answered: {e}"}
    except NotRecorded:
        return {"status": "not_recorded", "message": "This query is not in the recorded snapshot; use another one."}
    except Exception as e:
        return {"status": "error", "message": f"Search failed: {e}"}

    payloads = [result.as_payload() for result in results]
    return {
        "status": "success",
        "results": payloads,
        "total": len(payloads),
    }


def page_window(text: str, start_line: int = 1) -> dict[str, Any]:
    """``PAGE_WINDOW_LINES`` lines of ``text`` from ``start_line``; the note names the next one."""
    lines = text.splitlines(keepends=True)
    start = min(max(1, start_line), max(1, len(lines)))
    end = min(len(lines), start + PAGE_WINDOW_LINES - 1)
    window: dict[str, Any] = {
        "content": "".join(lines[start - 1:end]),
        "returned_lines": f"{start}-{end}",
        "total_lines": len(lines),
    }
    if end < len(lines):
        window["next_start_line"] = end + 1
        window["note"] = f"Lines {start}-{end} of {len(lines)}. Read on with start_line={end + 1}."
    return window


@dataclass(frozen=True)
class FetchedPage:
    url: str
    body: str
    content_type: str


def _http_get(url: str) -> FetchedPage | None:
    """GET with a browser fingerprint, which documentation hosts behind bot protection accept."""
    client = primp.Client(impersonate="random", impersonate_os="random", timeout=20, follow_redirects=True)
    response = client.get(url)
    if response.status_code != 200:
        return None
    headers = {key.lower(): value for key, value in (response.headers or {}).items()}
    return FetchedPage(url=str(response.url or url), body=response.text, content_type=headers.get("content-type", ""))


#: Meta-refresh redirects followed before a page counts as unreadable.
MAX_REFRESH_HOPS = 2


def _fetch_page_text(url: str, get: Callable[[str], FetchedPage | None] = _http_get) -> str | None:
    """The page's main text with its code blocks, or the raw file behind a GitHub file page.

    None when it cannot be fetched. A meta-refresh redirect is followed; a body that is not HTML
    (a raw README, JSON) is returned as it came.
    """
    target = raw_source_url(url) or url
    for _ in range(MAX_REFRESH_HOPS + 1):
        try:
            page = call_with_deadline(lambda: get(target), seconds=lookup_timeout_seconds())
        except Exception:  # noqa: BLE001 - any failure means the page is not available
            return None
        if page is None:
            return None
        follow = meta_refresh_target(page.body, page.url) if "<meta" in page.body[:20000].lower() else None
        if not follow or follow == target:
            break
        target = follow
    text = readable_text(page.url, page.body, page.content_type)
    return text if text.strip() else None


@tool_guard
def get_document(doc_id: str) -> dict:
    """
    Fetch the full text behind a search result, by the `doc_id` that
    `web_search` returned. Use it when a snippet is too short to decide
    whether a page really names a substitute library.

    Only available when searching a frozen corpus; live search has no
    document store and always reports an error.

    Args:
        doc_id: The `doc_id` field of a `web_search` result.

    Returns:
        {"status": "success", "doc_id": "...", "text": "..."}
    """
    text = active_backend().get_document(doc_id)
    if text is None:
        return {
            "status": "error",
            "message": f"No document {doc_id!r} in the active search backend",
        }
    return {"status": "success", "doc_id": doc_id, "text": text}


def _find_changelog_url(project_urls: dict) -> str | None:
    """Return the first changelog URL found in PyPI project_urls, or None."""
    for key in _CHANGELOG_URL_KEYS:
        if key in project_urls:
            return project_urls[key]
    # Case-insensitive fallback for non-standard key casing
    lower_map = {k.lower(): v for k, v in project_urls.items()}
    for key in _CHANGELOG_URL_KEYS:
        if key.lower() in lower_map:
            return lower_map[key.lower()]
    return None


def fetch_page_text(url: str) -> str | None:
    """Main text of a web page with its code blocks, read through the lookup cache; None when unreachable.

    An unreachable page is not recorded, so a later run may read it.
    """
    if _config.cache is None:
        return _fetch_page_text(url)
    return fetch_unless_none(_config.cache, _WEB_PAGE_SOURCE, canonical_url(url), lambda: _fetch_page_text(url))


def _fetch_url_content(url: str) -> str | None:
    """Fetch a URL and return its content as clean plain text. Returns None on any error."""
    try:
        response = httpx.get(url, follow_redirects=True, timeout=10.0)
        response.raise_for_status()
        return _html_to_text(response.text)
    except Exception:
        return None


def _html_to_text(html: str) -> str:
    """
    Convert HTML to readable plain text using BeautifulSoup.
    Removes scripts, styles, and navigation noise; preserves paragraph structure.
    """
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()

    # Preserve block-level spacing by inserting newlines before block elements
    for tag in soup.find_all(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "br"]):
        tag.insert_before("\n")

    text = soup.get_text(separator=" ")

    # Collapse excessive blank lines while keeping paragraph breaks
    lines = [line.strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)

    return cleaned
