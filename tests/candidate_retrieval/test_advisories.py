from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.models import EpssScore, VulnerabilityWarning
from candidate_retrieval.ranking.advisories import AdvisoryScreen
from candidate_retrieval.services.osv import Vulnerability

ECDSA = PackageRef("pypi", "ecdsa", "0.19.2")


class StubOSV:
    def __init__(self, vulnerabilities=(), error=None):
        self.vulnerabilities = list(vulnerabilities)
        self.error = error

    def vulnerabilities_on(self, ref):
        if self.error:
            raise self.error
        return list(self.vulnerabilities)


class StubExploitability:
    def __init__(self, kev=(), scores=None):
        self.kev = set(kev)
        self.scores = scores or {}

    def kev_ids(self):
        return set(self.kev)

    def epss_score(self, cve_id):
        return self.scores.get(cve_id)


def vulnerability(id_, *, records=None, status="open"):
    cves = [id_] if id_.startswith("CVE-") else []
    return Vulnerability(id=id_, record_ids=records or [f"GHSA-{id_}"], cve_ids=cves, status=status)


def screen(vulnerabilities=(), **kwargs):
    return AdvisoryScreen(
        osv=kwargs.pop("osv", StubOSV(vulnerabilities)),
        exploitability=StubExploitability(**kwargs),
    )


class TestDropReasons:
    def test_a_known_exploited_cve_drops_the_release(self):
        reasons = screen([vulnerability("CVE-1")], kev={"CVE-1"}).drop_reasons(ECDSA)

        assert reasons == ["known exploited vulnerability CVE-1 (CISA KEV)"]

    def test_an_open_cve_not_on_kev_does_not_drop_the_release(self):
        assert screen([vulnerability("CVE-1")]).drop_reasons(ECDSA) == []

    def test_a_malicious_package_report_drops_the_release(self):
        malware = vulnerability("MAL-2025-1", records=["MAL-2025-1"])

        assert screen([malware]).drop_reasons(ECDSA) == ["malicious package report MAL-2025-1"]

    def test_an_unpinned_candidate_cannot_be_checked(self):
        assert screen([vulnerability("CVE-1")], kev={"CVE-1"}).drop_reasons(
            PackageRef("pypi", "ecdsa")
        ) == []

    def test_an_unavailable_advisory_lookup_drops_nothing(self):
        failing = screen(osv=StubOSV(error=RuntimeError("osv down")))

        assert failing.drop_reasons(ECDSA) == []


class TestWarnings:
    def test_each_open_flaw_is_reported_with_its_epss_score(self):
        score = EpssScore(epss=0.0099, percentile=0.75, date="2026-10-10")

        warnings = screen([vulnerability("CVE-2024-23342")], scores={"CVE-2024-23342": score}).warnings(ECDSA)

        assert warnings == [
            VulnerabilityWarning(
                id="CVE-2024-23342", record_ids=["GHSA-CVE-2024-23342"], status="open", epss=score
            )
        ]

    def test_a_flaw_without_an_epss_score_is_reported_without_one(self):
        warnings = screen([vulnerability("GHSA-only", records=["GHSA-only"])]).warnings(ECDSA)

        assert [(w.id, w.epss) for w in warnings] == [("GHSA-only", None)]

    def test_a_flaw_no_record_can_evaluate_is_reported_as_unknown(self):
        warnings = screen([vulnerability("CVE-1", status="unknown")]).warnings(ECDSA)

        assert [w.status for w in warnings] == ["unknown"]
