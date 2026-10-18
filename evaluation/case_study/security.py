"""Security columns of the source and twin dependency graphs, and their deltas.

Always a before-and-after comparison over environment-resolved SBOMs, never an
absolute score. Columns are kept apart; introduced vulnerabilities are never
netted against eliminated ones. A gain counts only if the migration landed.
"""

from __future__ import annotations

import json
import re

import shutil
import subprocess
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from candidate_retrieval.ecosystems import Ecosystem
from models import SBOM


class AdvisoryLike(Protocol):
    id: str
    cvss_score: float | None

    @property
    def cve_ids(self) -> list[str]: ...


class VulnerabilitySource(Protocol):
    def open_vulns(self, ref) -> list: ...


class ExploitabilitySource(Protocol):
    def epss(self, cve_id: str) -> float: ...

    def kev_ids(self) -> set[str]: ...


class SbomRisk(BaseModel):
    components: int
    vuln_ids: list[str] = Field(default_factory=list)
    cvss_sum: float = 0.0
    epss_sum: float = 0.0
    kev_hits: int = 0
    #: Components whose lookup failed; the columns above are lower bounds when non-empty.
    lookup_failures: list[str] = Field(default_factory=list)

    @property
    def vuln_count(self) -> int:
        return len(self.vuln_ids)


class RiskScorer:
    def __init__(self, ecosystem: Ecosystem, *, osv: VulnerabilitySource, exploitability: ExploitabilitySource):
        self._ecosystem = ecosystem
        self._osv = osv
        self._exploitability = exploitability

    def risk(self, components: dict[str, str]) -> SbomRisk:
        """Per-SBOM columns over `{name: version}`, transitives included."""
        kev = self._exploitability.kev_ids()
        vuln_ids: set[str] = set()
        cvss_sum = epss_sum = 0.0
        kev_hits = 0
        failures: list[str] = []
        for name, version in sorted(components.items()):
            try:
                advisories = self._osv.open_vulns(self._ecosystem.ref(name, version))
            except Exception:
                failures.append(f"{name}@{version}")
                continue
            for advisory in advisories:
                if advisory.id in vuln_ids:
                    continue
                vuln_ids.add(advisory.id)
                cvss_sum += advisory.cvss_score or 0.0
                for cve in advisory.cve_ids:
                    epss_sum += self._exploitability.epss(cve)
                    kev_hits += cve in kev
        return SbomRisk(
            components=len(components),
            vuln_ids=sorted(vuln_ids),
            cvss_sum=round(cvss_sum, 4),
            epss_sum=round(epss_sum, 6),
            kev_hits=kev_hits,
            lookup_failures=failures,
        )


class SecurityDelta(BaseModel):
    source: SbomRisk
    twin: SbomRisk
    #: twin − source per column; negative is safer.
    delta: dict[str, float]
    introduced: list[str]
    eliminated: list[str]
    shared: list[str]
    target_cve: str | None
    target_cve_eliminated: bool | None
    landed: bool
    #: potential gain per column (source − twin), and the same gated on `landed`.
    potential_gain: dict[str, float]
    realised_gain: dict[str, float]


_COLUMNS = ("vuln_count", "cvss_sum", "epss_sum", "kev_hits", "components")


def _columns(risk: SbomRisk) -> dict[str, float]:
    return {
        "vuln_count": float(risk.vuln_count),
        "cvss_sum": risk.cvss_sum,
        "epss_sum": risk.epss_sum,
        "kev_hits": float(risk.kev_hits),
        "components": float(risk.components),
    }


def _mentions(vuln_ids: list[str], cve: str) -> bool:
    return any(cve == v or cve in v for v in vuln_ids)


def security_delta(source: SbomRisk, twin: SbomRisk, *, landed: bool, target_cve: str | None = None) -> SecurityDelta:
    s, t = _columns(source), _columns(twin)
    potential = {c: round(s[c] - t[c], 6) for c in _COLUMNS}
    source_ids, twin_ids = set(source.vuln_ids), set(twin.vuln_ids)
    return SecurityDelta(
        source=source,
        twin=twin,
        delta={c: round(t[c] - s[c], 6) for c in _COLUMNS},
        introduced=sorted(twin_ids - source_ids),
        eliminated=sorted(source_ids - twin_ids),
        shared=sorted(source_ids & twin_ids),
        target_cve=target_cve,
        target_cve_eliminated=None if target_cve is None else not _mentions(twin.vuln_ids, target_cve),
        landed=landed,
        potential_gain=potential,
        realised_gain={c: (v if landed else 0.0) for c, v in potential.items()},
    )


def sbom_components(path: Path) -> dict[str, str]:
    return SBOM.from_cyclonedx_json(path).as_dict()


def write_pip_sbom(pip_list_output: str, output: Path) -> None:
    """CycloneDX SBOM of an installed environment from `pip list --format json` (its last line)."""
    packages = json.loads(pip_list_output.strip().splitlines()[-1])
    components = []
    for package in packages:
        purl = f"pkg:pypi/{package['name'].lower()}@{package['version']}"
        components.append({"type": "library", "name": package["name"], "version": package["version"], "purl": purl, "bom-ref": purl})
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5", "components": components}, indent=2), encoding="utf-8")


_MAVEN_NODE = re.compile(r"^(?P<prefix>[| +\\-]*)(?P<group>[\w.\-]+):(?P<artifact>[\w.\-]+):[\w\-]+:(?:[\w.\-]+:)??"
                         r"(?P<version>[^:\s]+)(?::(?P<scope>compile|runtime|provided|test|system|import))?(?: .*)?$")


def write_maven_sbom(tree_output: str, output: Path) -> None:
    """CycloneDX SBOM from `mvn dependency:tree` text: compile and runtime dependencies, the project's modules left out."""
    modules: set[str] = set()
    found: dict[str, str] = {}
    for line in tree_output.splitlines():
        match = _MAVEN_NODE.match(line.rstrip())
        if match is None:
            continue
        name = f"{match['group']}:{match['artifact']}"
        if not match["prefix"]:
            modules.add(name)
        elif match["scope"] in ("compile", "runtime"):
            found.setdefault(name, match["version"])
    components = []
    for name, version in found.items():
        if name in modules:
            continue
        group, artifact = name.split(":", 1)
        purl = f"pkg:maven/{group}/{artifact}@{version}"
        components.append({"type": "library", "name": name, "version": version, "purl": purl, "bom-ref": purl})
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5", "components": components}, indent=2), encoding="utf-8")


def generate_sbom(repo_dir: Path, output: Path) -> bool:
    """CycloneDX SBOM of a built tree with Trivy; False when Trivy is not installed."""
    trivy = shutil.which("trivy")
    if trivy is None:
        return False
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [trivy, "fs", "--format", "cyclonedx", "--output", str(output), str(repo_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    return True
