from dataclasses import dataclass
from typing import Any, Callable, Protocol

import os
import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from tools.page_text import page_text, raw_source_url
from tools.search_backend import active_backend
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

    page = _cached(_CHANGELOG_PAGE_SOURCE, changelog_url, lambda: _fetch_page_text(changelog_url))
    result = {
        "status": "success",
        "package": package_name,
        "from_version": from_version,
        "to_version": to_version,
        "changelog_url": changelog_url,
        "changelog_content": None,
        "content_available": bool(page),
    }
    if page:
        window = _window(page, 1)
        result["changelog_content"] = window.pop("content")
        result.update(window)
        if "note" in window:
            result["note"] = f"Read the rest with read_page(changelog_url, start_line={window['next_start_line']})."
    return result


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

    Returns:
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
            "status": "error",
            "message": f"Search timed out after {lookup_timeout_seconds():.0f}s; proceed without it.",
        }
    except Exception as e:
        return {"status": "error", "message": f"Search failed: {e}"}

    payloads = [result.as_payload() for result in results]
    return {
        "status": "success",
        "results": payloads,
        "total": len(payloads),
    }


@tool_guard
def read_page(url: str, start_line: int = 1) -> dict:
    """
    Read a web page found by `web_search`, as text with its code examples.
    Use it on the most relevant result when a snippet does not show how the
    new API is called.

    Args:
        url: The `url` of a `web_search` result.
        start_line: First line to return; the note of a long page says where
            the next part starts.

    Returns:
        {"status": "success", "url": "...", "content": "...",
         "returned_lines": "1-150", "total_lines": 412, "note": "..."}
    """
    page = _cached(_WEB_PAGE_SOURCE, url, lambda: _fetch_page_text(url))
    if not page:
        return {"status": "error", "message": f"Could not fetch {url}; read another result."}
    window = _window(page, start_line)
    window.pop("next_start_line", None)
    return {"status": "success", "url": url, **window}


def _window(text: str, start_line: int) -> dict[str, Any]:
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


def _fetch_page_text(url: str) -> str | None:
    """The page's main text with its code blocks, or the raw file behind a GitHub file page.

    None when it cannot be fetched. ddgs fetches with a browser fingerprint, which documentation
    hosts behind bot protection accept.
    """
    raw_url = raw_source_url(url)
    try:
        page = call_with_deadline(
            lambda: DDGS(timeout=20).extract(raw_url or url, fmt="text"), seconds=lookup_timeout_seconds()
        )
    except Exception:  # noqa: BLE001 - any failure means the page is not available
        return None
    content = page.get("content")
    if not isinstance(content, str):
        return None
    text = content if raw_url else page_text(content)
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
