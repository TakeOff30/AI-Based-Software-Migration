from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.ranking.features import FeatureCollector

PYPI = PyPIEcosystem()
SOURCE = PackageRef("pypi", "pandas", "1.5.3")
CANDIDATE = PackageRef("pypi", "polars", "0.20.0")


class StubDepsDev:
    def __init__(self, dependencies=None, error=None):
        self.dependencies = dependencies or {}
        self.error = error

    def dependency_names(self, ref):
        if self.error:
            raise self.error
        return set(self.dependencies.get(ref.name, set()))


class StubScorecard:
    def __init__(self, checks=None):
        self._checks = checks or {}

    def checks(self, ref):
        return dict(self._checks)


def collector(**kwargs):
    return FeatureCollector(
        PYPI,
        deps_dev=kwargs.pop("deps_dev", StubDepsDev()),
        scorecard=kwargs.pop("scorecard", StubScorecard()),
    )


class TestAddedDependencies:
    def test_counts_only_packages_the_source_does_not_already_bring_in(self):
        deps = StubDepsDev(dependencies={"polars": {"numpy", "pyarrow", "fsspec"}})

        features = collector(deps_dev=deps).features_for(
            CANDIDATE, source_dependencies={"numpy", "pytz"}
        )

        assert features.added_dependencies == 2

    def test_without_the_source_dependencies_the_column_is_unknown(self):
        deps = StubDepsDev(dependencies={"polars": {"numpy"}})

        assert collector(deps_dev=deps).features_for(CANDIDATE).added_dependencies is None

    def test_a_failed_dependency_lookup_is_unknown_rather_than_zero(self):
        deps = StubDepsDev(error=RuntimeError("deps.dev down"))

        features = collector(deps_dev=deps).features_for(CANDIDATE, source_dependencies=set())

        assert features.added_dependencies is None


class TestScorecardColumns:
    def test_the_three_checks_are_carried_through(self):
        scorecard = StubScorecard({"maintained": 10.0, "code_review": 4.0, "security_policy": 0.0})

        features = collector(scorecard=scorecard).features_for(CANDIDATE)

        assert (
            features.scorecard_maintained,
            features.scorecard_code_review,
            features.scorecard_security_policy,
        ) == (10.0, 4.0, 0.0)

    def test_a_missing_scorecard_stays_unknown_rather_than_zero(self):
        features = collector().features_for(CANDIDATE)

        assert features.scorecard_maintained is None
        assert features.scorecard_security_policy is None


class TestResilience:
    def test_an_unpinned_candidate_gets_unknown_metrics(self):
        features = collector().features_for(PackageRef("pypi", "polars"), source_dependencies=set())

        assert features.added_dependencies is None
        assert features.scorecard_maintained is None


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
        assert all(c.features.added_dependencies == 0 for c in annotated)
