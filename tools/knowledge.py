import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any, Callable, TypeVar

import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from utils.agent_utils import tool_guard

_T = TypeVar("_T")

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

_DEFAULT_KNOWLEDGE_TIMEOUT_SECONDS = 45.0
_DEFAULT_HTTP_TIMEOUT_SECONDS = 15.0
_DEFAULT_CHANGELOG_MAX_BYTES = 524_288


def knowledge_timeout_seconds() -> float:
    """Wall-clock cap for DuckDuckGo search (``TOOL_KNOWLEDGE_TIMEOUT_SECONDS``)."""
    raw = os.getenv("TOOL_KNOWLEDGE_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return _DEFAULT_KNOWLEDGE_TIMEOUT_SECONDS
    return max(5.0, float(raw))


def http_timeout_seconds() -> float:
    """httpx timeout for PyPI/changelog fetches (``TOOL_HTTP_TIMEOUT_SECONDS``)."""
    raw = os.getenv("TOOL_HTTP_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return _DEFAULT_HTTP_TIMEOUT_SECONDS
    return max(3.0, float(raw))


def changelog_max_bytes() -> int:
    """Max downloaded changelog HTML size (``TOOL_CHANGELOG_MAX_BYTES``)."""
    raw = os.getenv("TOOL_CHANGELOG_MAX_BYTES", "").strip()
    if not raw:
        return _DEFAULT_CHANGELOG_MAX_BYTES
    return max(4096, int(raw))


def _run_with_timeout(seconds: float, func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Run a blocking callable in a worker thread with a hard wall-clock limit."""
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(func, *args, **kwargs)
        try:
            return future.result(timeout=seconds)
        except FuturesTimeoutError as exc:
            raise TimeoutError(f"Timed out after {seconds}s") from exc


def _ddgs_text_search(query: str, max_results: int) -> list[dict[str, Any]]:
    with DDGS() as ddgs:
        return list(ddgs.text(query, max_results=max_results))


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
    pypi_url = f"https://pypi.org/pypi/{package_name}/json"
    timeout = http_timeout_seconds()

    try:
        response = httpx.get(pypi_url, follow_redirects=True, timeout=timeout)
        response.raise_for_status()
        data = response.json()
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

    changelog_content = _fetch_url_content(changelog_url)

    return {
        "status": "success",
        "package": package_name,
        "from_version": from_version,
        "to_version": to_version,
        "changelog_url": changelog_url,
        "changelog_content": changelog_content,
        "content_available": changelog_content is not None,
    }


@tool_guard
def web_search(query: str, max_results: int = 5) -> dict:
    """
    Search the web for information about API changes, deprecations, and
    migration patterns using the DuckDuckGo Instant Answer API. Use this
    when fetch_changelog does not provide enough detail about a specific
    breaking change.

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
              "snippet": "..."
            },
            ...
          ],
          "total": 5
        }
    """
    timeout = knowledge_timeout_seconds()
    try:
        hits = _run_with_timeout(
            timeout,
            _ddgs_text_search,
            query,
            max_results,
        )
    except TimeoutError:
        return {
            "status": "error",
            "message": f"DuckDuckGo search timed out after {timeout}s",
        }
    except Exception as e:
        return {"status": "error", "message": f"DuckDuckGo search failed: {e}"}

    results = [
        {"title": h.get("title", ""), "url": h.get("href", ""), "snippet": h.get("body", "")}
        for h in hits
    ]

    return {
        "status": "success",
        "results": results,
        "total": len(results),
    }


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
    timeout = http_timeout_seconds()
    max_bytes = changelog_max_bytes()
    try:
        response = httpx.get(url, follow_redirects=True, timeout=timeout)
        response.raise_for_status()
        raw = response.content
        if len(raw) > max_bytes:
            raw = raw[:max_bytes]
        html = raw.decode(response.encoding or "utf-8", errors="replace")
        return _html_to_text(html)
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
