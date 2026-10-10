"""What a release's open advisories decide: a hard drop, or a warning next to the candidate.

Advisory counts and CVSS sums are not scored. On a latest release they are almost
always zero, and when they are not they reflect how many databases recorded a flaw
rather than how unsafe the code is. Two facts are strong enough to remove a
candidate: a CVE on CISA's Known Exploited Vulnerabilities catalog, and an OpenSSF
malicious-package report. Every other open flaw is shown with its EPSS score.
"""

from __future__ import annotations

import logging
from typing import Protocol

from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.models import EpssScore, VulnerabilityWarning
from candidate_retrieval.services.osv import Vulnerability

logger = logging.getLogger(__name__)


class VulnerabilitySource(Protocol):
    def vulnerabilities_on(self, ref: PackageRef) -> list[Vulnerability]: ...


class ExploitationSource(Protocol):
    def kev_ids(self) -> set[str]: ...

    def epss_score(self, cve_id: str) -> EpssScore | None: ...


class AdvisoryScreen:
    def __init__(self, *, osv: VulnerabilitySource, exploitability: ExploitationSource):
        self._osv = osv
        self._exploitability = exploitability
        self._kev: set[str] | None = None

    def drop_reasons(self, ref: PackageRef) -> list[str]:
        vulnerabilities = self._vulnerabilities(ref)
        reasons = [
            f"malicious package report {vulnerability.id}"
            for vulnerability in vulnerabilities
            if vulnerability.malicious
        ]
        known_exploited = self._kev_ids() if vulnerabilities else set()
        reasons += [
            f"known exploited vulnerability {cve} (CISA KEV)"
            for vulnerability in vulnerabilities
            if vulnerability.status == "open"
            for cve in vulnerability.cve_ids
            if cve in known_exploited
        ]
        return reasons

    def warnings(self, ref: PackageRef) -> list[VulnerabilityWarning]:
        return [
            VulnerabilityWarning(
                id=vulnerability.id,
                record_ids=vulnerability.record_ids,
                status=vulnerability.status,
                epss=self._epss(vulnerability),
            )
            for vulnerability in self._vulnerabilities(ref)
        ]

    def _vulnerabilities(self, ref: PackageRef) -> list[Vulnerability]:
        if ref.version is None:
            return []
        try:
            return self._osv.vulnerabilities_on(ref)
        except Exception as exc:
            logger.warning("Advisory lookup failed for %s (%s); nothing to report", ref, exc)
            return []

    def _kev_ids(self) -> set[str]:
        if self._kev is None:
            try:
                self._kev = self._exploitability.kev_ids()
            except Exception as exc:
                logger.warning("KEV catalog unavailable (%s); no KEV drops", exc)
                return set()
        return self._kev

    def _epss(self, vulnerability: Vulnerability) -> EpssScore | None:
        if not vulnerability.cve_ids:
            return None
        try:
            return self._exploitability.epss_score(vulnerability.cve_ids[0])
        except Exception as exc:
            logger.warning("EPSS lookup failed for %s (%s)", vulnerability.cve_ids[0], exc)
            return None
