import httpx
from urllib.parse import urlencode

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

_DUCKDUCKGO_URL = "https://api.duckduckgo.com/"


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
    params = urlencode({"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"})
    url = f"{_DUCKDUCKGO_URL}?{params}"

    try:
        response = httpx.get(url, follow_redirects=True, timeout=10.0)
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        return {"status": "error", "message": f"DuckDuckGo search failed: {e}"}

    results = []

    # RelatedTopics contains the most useful structured results
    for topic in data.get("RelatedTopics", []):
        if len(results) >= max_results:
            break
        # Each topic is either a direct result or a nested group — skip groups
        if "Text" in topic and "FirstURL" in topic:
            results.append({
                "title": topic.get("Text", "").split(" - ")[0],
                "url": topic["FirstURL"],
                "snippet": topic.get("Text", ""),
            })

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
    """Fetch the text content of a URL. Returns None on any error."""
    try:
        response = httpx.get(url, follow_redirects=True, timeout=10.0)
        response.raise_for_status()
        return response.text
    except Exception:
        return None
