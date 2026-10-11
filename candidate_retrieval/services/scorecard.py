"""OpenSSF Scorecard checks for a package's source repository.

deps.dev publishes Scorecard only for the repositories in OpenSSF's weekly scan of
about one million critical projects, so popular libraries like altair have none.
For those, the Scorecard CLI scans the repository directly. It needs a
`GITHUB_AUTH_TOKEN` and only supports GitHub and GitLab, so a SourceForge project
like ruamel-yaml stays unscored. Results go through the snapshot store, because
Maintained looks at the last 90 days and changes from one run to the next.
"""

from __future__ import annotations

import json
import logging
import subprocess
from typing import Protocol

from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

SOURCE = "scorecard"
SCANNABLE_HOSTS = ("github.com", "gitlab.com")
CHECKS = ("Maintained", "Code-Review", "Security-Policy")


def scorecard_checks(checks: list[dict]) -> dict[str, float]:
    """`Code-Review: 4` as `code_review: 4.0`; an inconclusive -1 is left out."""
    scores = {}
    for check in checks or []:
        name = str(check.get("name", "")).lower().replace("-", "_")
        try:
            score = float(check.get("score"))
        except (TypeError, ValueError):
            continue
        if name and score >= 0:
            scores[name] = score
    return scores


class PublishedScorecards(Protocol):
    def source_repository(self, ref: PackageRef) -> str | None: ...

    def project_scorecard(self, repository: str) -> dict[str, float]: ...


class RepositoryLinks(Protocol):
    def source_repository(self, name: str) -> str | None: ...


class ScorecardCli:
    def __init__(self, *, timeout: float = 300.0):
        self._timeout = timeout

    def run(self, repository: str) -> dict:
        completed = subprocess.run(
            ["scorecard", f"--repo={repository}", f"--checks={','.join(CHECKS)}", "--format=json"],
            check=True,
            capture_output=True,
            text=True,
            timeout=self._timeout,
        )
        return json.loads(completed.stdout)


class ScorecardService:
    def __init__(
        self,
        store: SnapshotStore,
        *,
        deps_dev: PublishedScorecards,
        registry: RepositoryLinks,
        cli: ScorecardCli | None = None,
    ):
        self._store = store
        self._deps_dev = deps_dev
        self._registry = registry
        self._cli = cli or ScorecardCli()

    def checks(self, ref: PackageRef) -> dict[str, float]:
        repository = self._deps_dev.source_repository(ref)
        if repository:
            published = self._deps_dev.project_scorecard(repository)
            if published:
                return published
        repository = repository or self._registry.source_repository(ref.name)
        if repository is None or repository.split("/")[0] not in SCANNABLE_HOSTS:
            return {}
        try:
            payload = self._store.fetch(SOURCE, repository, lambda: self._cli.run(repository))
        except Exception as exc:
            logger.warning("Scorecard CLI failed for %s (%s)", repository, exc)
            return {}
        return scorecard_checks(payload.get("checks", []))
