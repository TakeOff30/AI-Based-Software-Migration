"""Release-level facts the gate needs: does this version exist, and is it withdrawn?

A yanked PyPI release or a relocated Maven artifact is a free, deterministic
"do not recommend" that costs one lookup.
"""

from __future__ import annotations

import logging

import httpx

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

PYPI_URL = "https://pypi.org/pypi"
MAVEN_SEARCH_URL = "https://search.maven.org/solrsearch/select"
SOURCE = "registry"


class RegistryService:
    """Yank and typosquat checks for both ecosystems."""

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
