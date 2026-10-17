from candidate_retrieval.ecosystems import PyPIEcosystem
from candidate_retrieval.services.osv import Advisory
import json
from pathlib import Path

from evaluation.case_study.security import RiskScorer, sbom_components, security_delta, write_maven_sbom


class FakeOSV:
    def __init__(self, table):
        self.table = table

    def open_vulns(self, ref):
        return self.table.get((ref.name, ref.version), [])


class FakeExploitability:
    def epss(self, cve_id):
        return {"CVE-1": 0.5, "CVE-2": 0.1}.get(cve_id, 0.0)

    def kev_ids(self):
        return {"CVE-1"}


def _advisory(id_, cve, cvss):
    return Advisory(id=id_, aliases=[cve], cvss_score=cvss)


def test_risk_columns_and_gated_delta():
    osv = FakeOSV({
        ("requests", "2.0.0"): [_advisory("GHSA-a", "CVE-1", 9.8)],
        ("urllib3", "1.0"): [_advisory("GHSA-b", "CVE-2", 5.0)],
        ("httpx", "0.27.0"): [_advisory("GHSA-b", "CVE-2", 5.0)],
    })
    scorer = RiskScorer(PyPIEcosystem(), osv=osv, exploitability=FakeExploitability())

    source = scorer.risk({"requests": "2.0.0", "urllib3": "1.0"})
    twin = scorer.risk({"httpx": "0.27.0"})

    assert source.vuln_ids == ["GHSA-a", "GHSA-b"] and source.kev_hits == 1 and source.epss_sum == 0.6
    assert twin.vuln_ids == ["GHSA-b"] and twin.components == 1

    landed = security_delta(source, twin, landed=True, target_cve="GHSA-a")
    broken = security_delta(source, twin, landed=False, target_cve="GHSA-a")

    assert landed.eliminated == ["GHSA-a"] and landed.shared == ["GHSA-b"] and landed.introduced == []
    assert landed.target_cve_eliminated is True
    assert landed.delta["vuln_count"] == -1.0 and landed.realised_gain["kev_hits"] == 1.0
    assert broken.potential_gain == landed.potential_gain
    assert all(v == 0.0 for v in broken.realised_gain.values())


TREE = """org.apache.ds:ds-common:jar:1.2.1-SNAPSHOT
+- com.alibaba:fastjson:jar:1.2.61:compile
+- junit:junit:jar:4.12:test
\\- org.slf4j:slf4j-api:jar:1.7.25:compile
org.apache.ds:ds-api:jar:1.2.1-SNAPSHOT
+- org.apache.ds:ds-common:jar:1.2.1-SNAPSHOT:compile
|  \\- com.alibaba:fastjson:jar:1.2.61:compile
+- javax.servlet:javax.servlet-api:jar:3.1.0:provided
\\- io.netty:netty-all:jar:linux-x86_64:4.1.33.Final:runtime
"""


def test_a_maven_sbom_lists_runtime_dependencies_without_the_projects_own_modules(tmp_path: Path):
    write_maven_sbom(TREE, tmp_path / "sbom.json")

    assert sbom_components(tmp_path / "sbom.json") == {
        "com.alibaba:fastjson": "1.2.61", "org.slf4j:slf4j-api": "1.7.25", "io.netty:netty-all": "4.1.33.Final"}
    purls = {c["purl"] for c in json.loads((tmp_path / "sbom.json").read_text())["components"]}
    assert "pkg:maven/com.alibaba/fastjson@1.2.61" in purls
