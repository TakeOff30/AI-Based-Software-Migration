"""Advisory lookups against OSV, for both PyPI and Maven.

"A safer version of the same library" is a computation here, not something an
agent reads off a blog: OSV states affected ranges as half-open intervals over the
ecosystem's own release order, so the nearest clean release follows from the data.
Every request goes through the snapshot store, so a replay run sees the advisories
exactly as they stood when the snapshot was taken.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Literal

import httpx
from pydantic import BaseModel, Field

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

OSV_QUERY_URL = "https://api.osv.dev/v1/query"
SOURCE = "osv"

#: Range kinds whose boundaries are comparable with the ecosystem's version order.
_ORDERED_RANGE_TYPES = {"ECOSYSTEM", "SEMVER"}


class Advisory(BaseModel):
    id: str
    aliases: list[str] = Field(default_factory=list)
    summary: str = ""
    published: str | None = None
    cvss_score: float | None = None
    #: Versions named by `fixed` events for this package, in payload order.
    fixed_versions: list[str] = Field(default_factory=list)

    @property
    def cve_ids(self) -> list[str]:
        return [alias for alias in self.aliases if alias.startswith("CVE-")]


class Vulnerability(BaseModel):
    """One flaw, merged across the advisory records that name each other as aliases.

    GHSA and PYSEC often record the same flaw, so counting records counts it twice.
    """

    #: The lowest CVE id, else the lowest record id.
    id: str
    record_ids: list[str]
    cve_ids: list[str] = Field(default_factory=list)
    #: `unknown` when no record of the flaw has a range this ecosystem can compare.
    status: Literal["open", "unknown"]

    @property
    def malicious(self) -> bool:
        """An OpenSSF malicious-packages report, published in OSV under `MAL-` ids."""
        return any(record_id.startswith("MAL-") for record_id in self.record_ids)


def _cvss_score(severities: Iterable[dict]) -> float | None:
    """Highest parseable CVSS base score across the advisory's severity entries."""
    from cvss import CVSS2, CVSS3, CVSS4

    parsers = {"CVSS_V2": CVSS2, "CVSS_V3": CVSS3, "CVSS_V4": CVSS4}
    scores: list[float] = []
    for severity in severities or []:
        parser = parsers.get(severity.get("type", ""))
        if parser is None:
            continue
        try:
            scores.append(float(parser(severity["score"]).base_score))
        except Exception:
            logger.debug("Unparseable CVSS vector: %r", severity.get("score"))
    return max(scores) if scores else None


class OSVService:
    def __init__(
        self,
        ecosystem: Ecosystem,
        store: SnapshotStore,
        *,
        timeout: float = 20.0,
    ):
        self._ecosystem = ecosystem
        self._store = store
        self._timeout = timeout

    def _query_osv(self, name: str) -> dict:
        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(
                OSV_QUERY_URL,
                json={
                    "package": {"name": name, "ecosystem": self._ecosystem.osv_ecosystem}
                },
            )
            response.raise_for_status()
            return response.json()

    def _payload(self, name: str) -> dict:
        key = f"{self._ecosystem.osv_ecosystem}/{name}"
        return self._store.fetch(SOURCE, key, lambda: self._query_osv(name))

    def _entries_for(self, vuln: dict, name: str) -> list[dict]:
        canonical = self._ecosystem.canonical(name)
        return [
            entry
            for entry in vuln.get("affected", [])
            if self._matches_package(entry, canonical)
        ]

    def _matches_package(self, entry: dict, canonical: str) -> bool:
        package = entry.get("package") or {}
        try:
            return self._ecosystem.canonical(package.get("name", "")) == canonical
        except ValueError:
            return False

    def _relevant_entries(self, name: str) -> list[tuple[dict, list[dict]]]:
        """Each advisory paired with the `affected` entries naming this package."""
        pairs = []
        for vuln in self._payload(name).get("vulns", []) or []:
            entries = self._entries_for(vuln, name)
            if entries:
                pairs.append((vuln, entries))
        return pairs

    def advisories(self, name: str) -> list[Advisory]:
        """Every advisory OSV holds for the package, regardless of version."""
        return [_advisory_from(vuln, entries) for vuln, entries in self._relevant_entries(name)]

    def open_vulns(self, ref: PackageRef) -> list[Advisory]:
        """Advisories that affect `ref.version`."""
        if ref.version is None:
            raise ValueError(f"open_vulns needs a pinned version, got {ref.name!r}")

        return [
            _advisory_from(vuln, entries)
            for vuln, entries in self._relevant_entries(ref.name)
            if any(self._affects(entry, ref.version) for entry in entries)
        ]

    def vulnerabilities_on(self, ref: PackageRef) -> list[Vulnerability]:
        """Distinct flaws open on `ref.version`, plus those no record lets us evaluate.

        A flaw is open when any record that can be evaluated says so. A record whose
        boundary cannot be compared (PYSEC's `last_affected: 2.10.0-NA`) has no say,
        so the GHSA record of the same flaw decides.
        """
        if ref.version is None:
            raise ValueError(f"vulnerabilities_on needs a pinned version, got {ref.name!r}")

        pairs = self._relevant_entries(ref.name)
        status_by_id = {
            vuln.get("id", ""): self._record_status(entries, ref.version) for vuln, entries in pairs
        }
        found = []
        for group in _group_by_alias([vuln for vuln, _ in pairs]):
            statuses = [status_by_id[vuln.get("id", "")] for vuln in group]
            if True in statuses:
                status = "open"
            elif False in statuses:
                continue
            else:
                status = "unknown"
            record_ids = sorted(vuln.get("id", "") for vuln in group)
            cve_ids = sorted(
                {
                    name
                    for vuln in group
                    for name in [vuln.get("id", ""), *(vuln.get("aliases") or [])]
                    if name.startswith("CVE-")
                }
            )
            found.append(
                Vulnerability(
                    id=cve_ids[0] if cve_ids else record_ids[0],
                    record_ids=record_ids,
                    cve_ids=cve_ids,
                    status=status,
                )
            )
        return sorted(found, key=lambda vulnerability: vulnerability.id)

    def fixed_versions_after(self, ref: PackageRef) -> list[str]:
        """Clean releases newer than `ref.version`, when `ref.version` is vulnerable.

        Candidates are every `fixed` boundary the package has, not only those of
        the currently-open advisories: when the fix for one advisory lands in a
        release that carries another, the useful answer is the next clean release
        rather than "nothing is safe". Each candidate is then checked against every
        advisory, so the result never trades one open advisory for another.
        """
        if not self.open_vulns(ref):
            return []

        current = self._ecosystem.version_key(ref.version)
        entries_by_advisory = self._relevant_entries(ref.name)
        all_entries = [entry for _, entries in entries_by_advisory for entry in entries]

        candidates = {
            version
            for entry in all_entries
            for version in _fixed_versions([entry])
            if self._ecosystem.version_key(version) > current
        }
        clean = [
            version
            for version in candidates
            if not any(self._affects(entry, version) for entry in all_entries)
        ]
        return sorted(clean, key=self._ecosystem.version_key)

    def _affects(self, entry: dict, version: str) -> bool:
        return self._status(entry, version) is True

    def _record_status(self, entries: list[dict], version: str) -> bool | None:
        statuses = [self._status(entry, version) for entry in entries]
        if True in statuses:
            return True
        return None if None in statuses else False

    def _status(self, entry: dict, version: str) -> bool | None:
        """Whether `entry` affects `version`; None when none of its ranges can be compared."""
        versions = entry.get("versions")
        if versions:
            return version in versions
        statuses = [
            self._in_range(range_.get("events", []), version)
            for range_ in entry.get("ranges", [])
            if range_.get("type") in _ORDERED_RANGE_TYPES
        ]
        if True in statuses:
            return True
        return False if False in statuses else None

    def _in_range(self, events: list[dict], version: str) -> bool | None:
        key = self._ecosystem.version_key
        target = key(version)

        boundaries: list[tuple[Any, int]] = []
        for event in events:
            for kind, order in (("introduced", 0), ("fixed", 1), ("last_affected", 2)):
                if kind in event:
                    if not self._ecosystem.is_comparable(str(event[kind])):
                        return None
                    boundaries.append((key(str(event[kind])), order))

        affected = False
        for boundary, order in sorted(boundaries, key=lambda pair: (pair[0], pair[1])):
            if order == 0 and boundary <= target:
                affected = True
            elif order == 1 and boundary <= target:
                affected = False
            elif order == 2 and boundary < target:
                affected = False
        return affected


def _group_by_alias(vulns: list[dict]) -> list[list[dict]]:
    """Records that share an id or alias, transitively, form one group."""
    groups: list[tuple[set[str], list[dict]]] = []
    for vuln in vulns:
        names = {vuln.get("id", ""), *(vuln.get("aliases") or [])}
        touching = [group for group in groups if group[0] & names]
        merged_names = names.union(*(group_names for group_names, _ in touching))
        merged = [record for _, records in touching for record in records] + [vuln]
        groups = [group for group in groups if all(group is not t for t in touching)]
        groups.append((merged_names, merged))
    return [records for _, records in groups]


def _fixed_versions(entries: list[dict]) -> list[str]:
    return [
        str(event["fixed"])
        for entry in entries
        for range_ in entry.get("ranges", [])
        if range_.get("type") in _ORDERED_RANGE_TYPES
        for event in range_.get("events", [])
        if "fixed" in event
    ]


def _advisory_from(vuln: dict, entries: list[dict]) -> Advisory:
    return Advisory(
        id=vuln.get("id", ""),
        aliases=list(vuln.get("aliases") or []),
        summary=vuln.get("summary", "") or "",
        published=vuln.get("published"),
        cvss_score=_cvss_score(vuln.get("severity")),
        fixed_versions=_fixed_versions(entries),
    )
