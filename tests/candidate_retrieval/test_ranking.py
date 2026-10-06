import pytest

from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.models import (
    CandidateFeatures,
    LibraryCandidate,
    RelationLabel,
)
from candidate_retrieval.ranking import (
    AnalogicalGate,
    RankingConfig,
    SecurityScorer,
    merge_ranking_config,
)
from candidate_retrieval.services.api_surface import ApiObject

PYPI = PyPIEcosystem()
SOURCE = PackageRef("pypi", "pandas", "1.5.3")


def candidate(name, *, kind="substitution", evidence=("d1",), features=None, label=None, version=None):
    return LibraryCandidate(
        ref=PackageRef("pypi", name, version),
        kind=kind,
        sources=["web"],
        relation_label=label or RelationLabel.COMPETITOR,
        evidence_ids=list(evidence),
        features=features or CandidateFeatures(),
    )


class StubSurface:
    def __init__(self, by_name):
        self.by_name = by_name

    def surface(self, ref):
        return {
            path: ApiObject(path, "function")
            for path in self.by_name.get(ref.name, [])
        }


def gate(surface_by_name, members=("read_csv", "DataFrame"), **kwargs):
    return AnalogicalGate(
        PYPI,
        api_surface=StubSurface(surface_by_name),
        source_members=list(members),
        config=kwargs.pop("config", RankingConfig(min_coverage=0.5)),
        **kwargs,
    )


class TestGateDrops:
    def test_unrelated_candidates_never_reach_the_ranking(self):
        kept = gate({"polars": ["polars.read_csv", "polars.DataFrame"]}).apply(
            SOURCE, [candidate("polars", label=RelationLabel.UNRELATED)]
        )

        assert kept == []

    def test_a_substitution_without_evidence_is_dropped(self):
        kept = gate({"polars": ["polars.read_csv", "polars.DataFrame"]}).apply(
            SOURCE, [candidate("polars", evidence=())]
        )

        assert kept == []

    def test_a_version_candidate_needs_no_evidence(self):
        """Version upgrades come from advisory ranges, not from search."""
        kept = gate({"pandas": ["pandas.read_csv", "pandas.DataFrame"]}).apply(
            SOURCE, [candidate("pandas", kind="version", evidence=(), version="2.2.0")]
        )

        assert [c.ref.name for c in kept] == ["pandas"]

    def test_coverage_exactly_at_the_threshold_is_kept(self):
        evaluated = gate({"tinylib": ["tinylib.read_csv"]})._evaluate(
            SOURCE, candidate("tinylib")
        )

        assert evaluated.gate.api_coverage == 0.5
        assert evaluated.gate.passed is True

    def test_coverage_below_the_threshold_is_dropped_with_a_stated_reason(self):
        evaluated = gate(
            {"tinylib": ["tinylib.read_csv"]},
            members=("read_csv", "DataFrame", "to_parquet"),
        )._evaluate(SOURCE, candidate("tinylib"))

        assert evaluated.gate.api_coverage == pytest.approx(1 / 3)
        assert evaluated.gate.passed is False
        assert "API coverage" in evaluated.gate.drop_reasons[0]

    def test_a_substitution_with_an_unavailable_api_surface_is_dropped(self):
        """With no surface there is no evidence the package is analogical at all."""
        evaluated = gate({})._evaluate(SOURCE, candidate("ghost"))

        assert evaluated.gate.api_coverage_measured is False
        assert evaluated.gate.passed is False

    def test_a_version_candidate_survives_an_unavailable_api_surface(self):
        """PyYAML 5.4 has no wheel for current Python and its sdist will not build,
        so its surface is unextractable — but it is still the release that closes
        the advisory, and is analogical by construction."""
        evaluated = gate({})._evaluate(
            SOURCE, candidate("pyyaml", kind="version", evidence=(), version="5.4")
        )

        assert evaluated.gate.api_coverage_measured is False
        assert evaluated.gate.passed is True

    def test_yanked_and_typosquat_candidates_are_dropped(self):
        class Unhealthy:
            def is_yanked(self, ref):
                return ref.name == "yanked-lib"

            def is_typosquat(self, source, ref):
                return ref.name == "pandaz"

        surfaces = {
            "yanked-lib": ["yanked-lib.read_csv", "yanked-lib.DataFrame"],
            "pandaz": ["pandaz.read_csv", "pandaz.DataFrame"],
            "polars": ["polars.read_csv", "polars.DataFrame"],
        }
        kept = gate(surfaces, health=Unhealthy()).apply(
            SOURCE,
            [candidate("yanked-lib"), candidate("pandaz"), candidate("polars")],
        )

        assert [c.ref.name for c in kept] == ["polars"]

    def test_every_drop_reason_is_recorded_not_just_the_first(self):
        evaluated = gate({})._evaluate(
            SOURCE, candidate("ghost", evidence=(), label=RelationLabel.UNRELATED)
        )

        assert len(evaluated.gate.drop_reasons) == 3


class TestGateMapping:
    def test_a_proposed_mapping_is_verified_against_the_real_surface(self):
        proposed = {"read_csv": "polars.read_csv", "DataFrame": "polars.Invented"}

        evaluated = gate(
            {"polars": ["polars.read_csv", "polars.DataFrame"]},
            propose_mapping=lambda members, surface: proposed,
        )._evaluate(SOURCE, candidate("polars"))

        # Only read_csv survives verification, so coverage is 1 of 2 members.
        assert evaluated.gate.api_coverage == 0.5

    def test_a_fully_hallucinated_mapping_scores_zero(self):
        evaluated = gate(
            {"polars": ["polars.read_csv"]},
            propose_mapping=lambda members, surface: {"read_csv": "polars.nope"},
        )._evaluate(SOURCE, candidate("polars"))

        assert evaluated.gate.api_coverage == 0.0


class TestGatePrior:
    def test_prior_support_is_recorded_but_never_required(self):
        class Prior:
            def support(self, ecosystem, source, target):
                return 7 if target == "polars" else 0

        kept = gate(
            {
                "polars": ["polars.read_csv", "polars.DataFrame"],
                "vaex": ["vaex.read_csv", "vaex.DataFrame"],
            },
            prior=Prior(),
        ).apply(SOURCE, [candidate("polars"), candidate("vaex")])

        by_name = {c.ref.name: c.gate.prior_support for c in kept}
        assert by_name == {"polars": 7, "vaex": 0}


class TestSecurityScore:
    def test_lower_risk_sorts_first(self):
        safe = candidate("safe", features=CandidateFeatures(vd_cvss=0.0, kev_hits=0))
        risky = candidate("risky", features=CandidateFeatures(vd_cvss=9.8, kev_hits=2))

        ranked = SecurityScorer().rank([risky, safe])

        assert [c.ref.name for c in ranked] == ["safe", "risky"]

    @pytest.mark.parametrize("column", ["vd_cvss", "epss_exposure", "kev_hits", "transitive_count"])
    def test_each_risk_column_increases_the_score(self, column):
        low = candidate("low", features=CandidateFeatures(**{column: 0}))
        high = candidate("high", features=CandidateFeatures(**{column: 10}))

        scores = SecurityScorer().score_all([low, high])

        assert scores[low.key] < scores[high.key]

    @pytest.mark.parametrize("column", ["scorecard_overall", "dependents"])
    def test_columns_where_more_is_safer_are_inverted(self, column):
        weak = candidate("weak", features=CandidateFeatures(**{column: 1}))
        strong = candidate("strong", features=CandidateFeatures(**{column: 9}))

        scores = SecurityScorer().score_all([weak, strong])

        assert scores[strong.key] < scores[weak.key]

    def test_a_missing_column_is_neither_evidence_of_risk_nor_of_safety(self):
        unknown = candidate("unknown", features=CandidateFeatures(scorecard_overall=None))
        known = candidate("known", features=CandidateFeatures(scorecard_overall=5.0))

        scores = SecurityScorer().score_all([unknown, known])

        assert scores[unknown.key] == scores[known.key]

    def test_ranking_is_stable_across_repeated_calls(self):
        candidates = [
            candidate("b", features=CandidateFeatures(vd_cvss=5.0)),
            candidate("a", features=CandidateFeatures(vd_cvss=5.0)),
            candidate("c", features=CandidateFeatures(vd_cvss=1.0)),
        ]

        runs = [[c.ref.name for c in SecurityScorer().rank(candidates)] for _ in range(5)]

        assert all(run == runs[0] for run in runs)

    def test_equal_risk_breaks_on_coverage_then_name(self):
        low_coverage = candidate("aaa")
        high_coverage = candidate("zzz")
        low_coverage.gate.api_coverage = 0.2
        high_coverage.gate.api_coverage = 0.9

        ranked = SecurityScorer().rank([low_coverage, high_coverage])

        assert [c.ref.name for c in ranked] == ["zzz", "aaa"]

    def test_a_better_fit_outranks_a_safer_candidate(self):
        """numpy matched PyYAML's `load` and `dump` by name and won on popularity alone."""
        popular = candidate("numpy", features=CandidateFeatures(dependents=168192))
        fitting = candidate("ruamel-yaml", features=CandidateFeatures(dependents=7516))
        popular.gate.api_coverage = 0.2
        fitting.gate.api_coverage = 0.9

        ranked = SecurityScorer().rank([popular, fitting])

        assert [c.ref.name for c in ranked] == ["ruamel-yaml", "numpy"]

    def test_within_a_coverage_band_the_safer_candidate_wins(self):
        safer = candidate("safer", features=CandidateFeatures(vd_cvss=0.0))
        riskier = candidate("riskier", features=CandidateFeatures(vd_cvss=9.8))
        safer.gate.api_coverage = 0.91
        riskier.gate.api_coverage = 0.99

        ranked = SecurityScorer().rank([riskier, safer])

        assert [c.ref.name for c in ranked] == ["safer", "riskier"]

    def test_an_unmeasured_version_candidate_ranks_as_a_full_fit(self):
        """PyYAML 5.4's surface cannot be built, but it is the same library as the source."""
        upgrade = candidate("pyyaml", kind="version", evidence=(), version="5.4")
        upgrade.gate.api_coverage_measured = False
        substitute = candidate("ruamel-yaml")
        substitute.gate.api_coverage = 0.9

        ranked = SecurityScorer().rank([substitute, upgrade])

        assert [c.ref.name for c in ranked] == ["pyyaml", "ruamel-yaml"]

    def test_weights_change_the_order(self):
        heavy_deps = candidate(
            "heavy", features=CandidateFeatures(vd_cvss=1.0, transitive_count=100)
        )
        vulnerable = candidate(
            "vulnerable", features=CandidateFeatures(vd_cvss=9.0, transitive_count=1)
        )

        cvss_matters = merge_ranking_config({"weights": {"transitive_count": 0.0}})
        deps_matter = merge_ranking_config(
            {"weights": {"vd_cvss": 0.0, "transitive_count": 5.0}}
        )

        assert SecurityScorer(cvss_matters).rank([heavy_deps, vulnerable])[0].ref.name == "heavy"
        assert (
            SecurityScorer(deps_matter).rank([heavy_deps, vulnerable])[0].ref.name
            == "vulnerable"
        )


class TestRankingConfig:
    def test_unknown_weights_are_ignored_rather_than_silently_added(self):
        config = merge_ranking_config({"weights": {"made_up_column": 3.0}})

        assert "made_up_column" not in config.weights

    def test_non_numeric_values_fall_back_to_the_default(self):
        config = merge_ranking_config({"weights": {"vd_cvss": "lots"}, "min_coverage": "half"})

        assert config.weights["vd_cvss"].weight == 1.0
        assert config.min_coverage == 0.2
