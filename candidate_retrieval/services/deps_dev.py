"""Package metadata from deps.dev: dependency graphs, Scorecard, dependents.

Everything goes through the snapshot store, so the attack-surface and maintenance
columns a run scored on can be reproduced later even though the live API moves.
"""

from __future__ import annotations

import logging

import httpx

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

BASE_URL = "https://api.deps.dev/v3alpha"
SOURCE = "deps_dev"

#: deps.dev names ecosystems in upper case.
_SYSTEMS = {"pypi": "PYPI", "maven": "MAVEN"}


class DepsDevService:
    def __init__(self, ecosystem: Ecosystem, store: SnapshotStore, *, timeout: float = 30.0):
        self._ecosystem = ecosystem
        self._store = store
        self._timeout = timeout

    @property
    def system(self) -> str:
        return _SYSTEMS[self._ecosystem.name]

    def _get(self, path: str) -> dict:
        def fetch() -> dict:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.get(f"{BASE_URL}{path}")
                if response.status_code == 404:
                    return {}
                response.raise_for_status()
                return response.json()

        return self._store.fetch(SOURCE, path, fetch)

    def _version_path(self, ref: PackageRef) -> str:
        name = httpx.URL(path=self._ecosystem.canonical(ref.name)).path.lstrip("/")
        quoted_name = name.replace("/", "%2F")
        return f"/systems/{self.system}/packages/{quoted_name}/versions/{ref.version}"

    def dependency_names(self, ref: PackageRef) -> set[str]:
        """Every transitive dependency of `ref`, excluding `ref` itself."""
        if ref.version is None:
            return set()

        payload = self._get(f"{self._version_path(ref)}:dependencies")
        canonical = self._ecosystem.canonical(ref.name)
        names = set()
        for node in payload.get("nodes", []) or []:
            node_name = (node.get("versionKey") or {}).get("name")
            if node_name and node_name != canonical:
                names.add(node_name)
        return names

    def dependents(self, ref: PackageRef) -> int:
        if ref.version is None:
            return 0
        payload = self._get(f"{self._version_path(ref)}:dependents")
        return int(payload.get("dependentCount") or 0)

    def scorecard(self, ref: PackageRef) -> dict[str, float]:
        """Scorecard overall and per-check scores for the package's source project."""
        if ref.version is None:
            return {}

        version = self._get(self._version_path(ref))
        project_key = _first_source_project(version)
        if project_key is None:
            return {}

        project = self._get(f"/projects/{project_key.replace('/', '%2F')}")
        scorecard = project.get("scorecard") or {}
        scores = {"overall": _as_float(scorecard.get("overallScore"))}
        for check in scorecard.get("checks", []) or []:
            name = str(check.get("name", "")).lower().replace("-", "_")
            score = _as_float((check.get("score") if isinstance(check, dict) else None))
            if name and score is not None:
                scores[name] = score
        return {key: value for key, value in scores.items() if value is not None}


def _first_source_project(version_payload: dict) -> str | None:
    for related in version_payload.get("relatedProjects", []) or []:
        key = (related.get("projectKey") or {}).get("id")
        if key and related.get("relationType") in (None, "SOURCE_REPO", "UNKNOWN"):
            return key
    for related in version_payload.get("relatedProjects", []) or []:
        key = (related.get("projectKey") or {}).get("id")
        if key:
            return key
    return None


def _as_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
