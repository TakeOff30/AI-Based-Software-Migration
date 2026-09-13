import pytest

from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.ranking.features import FeatureCollector
from candidate_retrieval.services.osv import Advisory

PYPI = PyPIEcosystem()
SOURCE = PackageRef("pypi", "pandas", "1.5.3")
CANDIDATE = PackageRef("pypi", "polars", "0.20.0")


class StubOSV:
    def __init__(self, advisories=None, error=None):
        self.advisories = advisories or []
        self.error = error

    def open_vulns(self, ref):
        if self.error:
            raise self.error
        return list(self.advisories)


class StubDepsDev:
    def __init__(self, dependencies=None, dependents=0, scorecard=None):
        self.dependencies = dependencies or {}
        self._dependents = dependents
        self._scorecard = scorecard or {}

    def dependency_names(self, ref):
        return set(self.dependencies.get(ref.name, set()))

    def dependents(self, ref):
        return self._dependents

    def scorecard(self, ref):
        return dict(self._scorecard)


class StubExploitability:
    def __init__(self, epss_by_cve=None, kev=None):
        self.epss_by_cve = epss_by_cve or {}
        self.kev = kev or set()

    def epss(self, cve_id):
        return self.epss_by_cve.get(cve_id, 0.0)

    def kev_ids(self):
        return set(self.kev)


def collector(**kwargs):
    return FeatureCollector(
        PYPI,
        osv=kwargs.pop("osv", StubOSV()),
        deps_dev=kwargs.pop("deps_dev", StubDepsDev()),
        exploitability=kwargs.pop("exploitability", StubExploitability()),
    )


class TestVulnerabilityColumns:
    def test_cvss_density_sums_the_open_advisories(self):
        osv = StubOSV(
            [
                Advisory(id="A", cvss_score=9.8),
                Advisory(id="B", cvss_score=4.3),
            ]
        )

        features = collector(osv=osv).features_for(CANDIDATE)

        assert features.vd_cvss == pytest.approx(14.1)
        assert features.open_vuln_count == 2

    def test_advisories_without_a_score_contribute_nothing_to_density(self):
        osv = StubOSV([Advisory(id="A", cvss_score=None)])

        features = collector(osv=osv).features_for(CANDIDATE)

        assert features.vd_cvss == 0.0
        assert features.open_vuln_count == 1

    def test_epss_exposure_sums_per_cve_probabilities(self):
        osv = StubOSV([Advisory(id="A", aliases=["CVE-1", "CVE-2"])])
        exploitability = StubExploitability(epss_by_cve={"CVE-1": 0.5, "CVE-2": 0.25})

        features = collector(osv=osv, exploitability=exploitability).features_for(CANDIDATE)

        assert features.epss_exposure == pytest.approx(0.75)

    def test_kev_hits_count_only_actively_exploited_cves(self):
        osv = StubOSV([Advisory(id="A", aliases=["CVE-1", "CVE-2", "GHSA-x"])])
        exploitability = StubExploitability(kev={"CVE-2"})

        features = collector(osv=osv, exploitability=exploitability).features_for(CANDIDATE)

        assert features.kev_hits == 1


class TestSurfaceColumns:
    def test_counts_transitive_dependencies(self):
        deps = StubDepsDev(dependencies={"polars": {"a", "b", "c"}})

        assert collector(deps_dev=deps).features_for(CANDIDATE).transitive_count == 3

    def test_shared_transitives_measure_lost_diversity(self):
        deps = StubDepsDev(dependencies={"polars": {"numpy", "pyarrow"}})

        features = collector(deps_dev=deps).features_for(
            CANDIDATE, source_dependencies={"numpy", "pytz"}
        )

        assert features.shared_transitives_with_source == 1

    def test_scorecard_scores_are_carried_through(self):
        deps = StubDepsDev(scorecard={"overall": 7.2, "maintained": 10.0})

        features = collector(deps_dev=deps).features_for(CANDIDATE)

        assert features.scorecard_overall == 7.2
        assert features.scorecard_maintained == 10.0

    def test_a_missing_scorecard_stays_unknown_rather_than_zero(self):
        features = collector().features_for(CANDIDATE)

        assert features.scorecard_overall is None
        assert features.scorecard_maintained is None


class TestResilience:
    def test_an_unpinned_candidate_gets_default_metrics(self):
        features = collector().features_for(PackageRef("pypi", "polars"))

        assert features.open_vuln_count == 0
        assert features.transitive_count == 0

    def test_one_failing_lookup_does_not_lose_the_candidate(self):
        features = collector(osv=StubOSV(error=RuntimeError("osv down"))).features_for(
            CANDIDATE
        )

        assert features.open_vuln_count == 0
        assert features.vd_cvss == 0.0


class TestAnnotate:
    def test_computes_the_source_dependency_set_once_for_every_candidate(self):
        from candidate_retrieval.models import LibraryCandidate

        class CountingDepsDev(StubDepsDev):
            def __init__(self):
                super().__init__(dependencies={"pandas": {"numpy"}, "polars": {"numpy"}})
                self.source_lookups = 0

            def dependency_names(self, ref):
                if ref.name == "pandas":
                    self.source_lookups += 1
                return super().dependency_names(ref)

        deps = CountingDepsDev()
        candidates = [
            LibraryCandidate(ref=CANDIDATE, kind="substitution"),
            LibraryCandidate(
                ref=PackageRef("pypi", "polars", "0.21.0"), kind="substitution"
            ),
        ]

        annotated = collector(deps_dev=deps).annotate(SOURCE, candidates)

        assert deps.source_lookups == 1
        assert all(c.features.shared_transitives_with_source == 1 for c in annotated)
