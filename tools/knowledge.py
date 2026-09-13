import httpx
from bs4 import BeautifulSoup
from tools.search_backend import active_backend
from utils.agent_utils import tool_guard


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
    pypi_url = f"https://pypi.org/pypi/{package_name}/json"

    try:
        response = httpx.get(pypi_url, follow_redirects=True, timeout=10.0)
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
        results = active_backend().search(query, max_results)
    except Exception as e:
        return {"status": "error", "message": f"Search failed: {e}"}

    payloads = [result.as_payload() for result in results]
    return {
        "status": "success",
        "results": payloads,
        "total": len(payloads),
    }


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
