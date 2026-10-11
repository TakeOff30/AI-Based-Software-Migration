"""Release-level facts the gate needs: does this version exist, and is it withdrawn?

A yanked PyPI release or a relocated Maven artifact is a free, deterministic
"do not recommend" that costs one lookup.
"""

from __future__ import annotations

import logging
import re
from xml.etree import ElementTree

import httpx

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.services.api_surface import MAVEN_CENTRAL
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

PYPI_URL = "https://pypi.org/pypi"
MAVEN_SEARCH_URL = "https://search.maven.org/solrsearch/select"
SOURCE = "registry"

_REPOSITORY_URL = re.compile(
    r"https?://(?:www\.)?(?P<host>github\.com|gitlab\.com)/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)", re.I
)
#: First path segments that are GitHub pages, not repository owners.
_NOT_OWNERS = {"sponsors", "orgs", "users", "settings", "marketplace"}


class RegistryService:
    """Yank and typosquat checks, and the latest release, for both ecosystems."""

    def __init__(
        self,
        ecosystem: Ecosystem,
        store: SnapshotStore,
        *,
        deps_dev=None,
        timeout: float = 30.0,
    ):
        self._ecosystem = ecosystem
        self._store = store
        self._deps_dev = deps_dev
        self._timeout = timeout

    def is_yanked(self, ref: PackageRef) -> bool:
        if self._ecosystem.name != "pypi" or ref.version is None:
            return False

        key = f"pypi/{ref.name}/{ref.version}"

        def fetch() -> dict:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.get(
                    f"{PYPI_URL}/{ref.name}/{ref.version}/json", follow_redirects=True
                )
                if response.status_code == 404:
                    return {}
                response.raise_for_status()
                return response.json()

        payload = self._store.fetch(SOURCE, key, fetch)
        return bool((payload.get("info") or {}).get("yanked"))

    def latest_version(self, name: str) -> str | None:
        """The newest stable release, or None when the registry does not know the package."""
        if self._ecosystem.name == "maven":
            return max(self.stable_versions(name), key=self._ecosystem.version_key, default=None)
        return self._pypi_project(name).get("latest")

    def stable_versions(self, name: str) -> set[str]:
        """Published final releases. PyPI counts a release only while it still has files."""
        published = (
            self._maven_versions(name)
            if self._ecosystem.name == "maven"
            else self.release_dates(name)
        )
        return {version for version in published if not self._ecosystem.is_prerelease(version)}

    def release_dates(self, name: str) -> dict[str, str]:
        """PyPI only: each release's first upload time, ISO 8601."""
        return self._pypi_project(name).get("released", {})

    def source_repository(self, name: str) -> str | None:
        """PyPI only: the GitHub or GitLab repository the project links, e.g. `github.com/vega/altair`."""
        if self._ecosystem.name != "pypi":
            return None
        for url in self._pypi_project(name).get("urls", []):
            match = _REPOSITORY_URL.match(url or "")
            if match and match["owner"].lower() not in _NOT_OWNERS:
                return f"{match['host'].lower()}/{match['owner']}/{match['repo'].removesuffix('.git')}"
        return None

    def _pypi_project(self, name: str) -> dict:
        def fetch() -> dict:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.get(f"{PYPI_URL}/{name}/json", follow_redirects=True)
                if response.status_code == 404:
                    return {}
                response.raise_for_status()
                payload = response.json()
            info = payload["info"]
            return {
                "latest": info["version"],
                "urls": [info.get("home_page") or "", *(info.get("project_urls") or {}).values()],
                "released": {
                    version: min(file["upload_time_iso_8601"] for file in files)
                    for version, files in payload["releases"].items()
                    if files
                },
            }

        return self._store.fetch(SOURCE, f"pypi/{name}/project", fetch)

    def _maven_versions(self, name: str) -> list[str]:
        group, artifact = self._ecosystem.canonical(name).split(":")

        def fetch() -> list[str]:
            url = f"{MAVEN_CENTRAL}/{group.replace('.', '/')}/{artifact}/maven-metadata.xml"
            with httpx.Client(timeout=self._timeout) as client:
                response = client.get(url, follow_redirects=True)
                if response.status_code == 404:
                    return []
                response.raise_for_status()
            return [
                node.text.strip()
                for node in ElementTree.fromstring(response.text).iter("version")
                if node.text and node.text.strip()
            ]

        return self._store.fetch(SOURCE, f"maven/{name}/versions", fetch)

    def is_typosquat(self, source: PackageRef, ref: PackageRef) -> bool:
        """A near-miss of the source name that is not the source itself."""
        if ref.name == source.name:
            return False
        return _edit_distance_at_most_one(source.name, ref.name)


def _edit_distance_at_most_one(left: str, right: str) -> bool:
    if abs(len(left) - len(right)) > 1:
        return False
    if left == right:
        return False

    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1

    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    for index in range(len(longer)):
        if longer[:index] + longer[index + 1 :] == shorter:
            return True
    return False
