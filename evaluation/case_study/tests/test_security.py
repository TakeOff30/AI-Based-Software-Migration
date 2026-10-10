from candidate_retrieval.ecosystems import PyPIEcosystem
from candidate_retrieval.services.exploitability import EpssScore
from candidate_retrieval.services.osv import Advisory
from evaluation.case_study.security import RiskScorer, security_delta


class FakeOSV:
    def __init__(self, table):
        self.table = table

    def open_vulns(self, ref):
        return self.table.get((ref.name, ref.version), [])


class FakeExploitability:
    def epss_score(self, cve_id):
        epss = {"CVE-1": 0.5, "CVE-2": 0.1}.get(cve_id)
        return EpssScore(epss=epss, percentile=0.9, date="2026-10-10") if epss is not None else None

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
