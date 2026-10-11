import math

import pytest

from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.models import (
    CandidateFeatures,
    LibraryCandidate,
    RelationLabel,
)
from candidate_retrieval.ranking import (
    DEFAULT_WEIGHTS,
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
    def __init__(self, by_name, kinds=None):
        self.by_name = by_name
        self.kinds = kinds or {}

    def surface(self, ref, *, include_imported=False):
        return {
            path: ApiObject(path, self.kinds.get(path, "function"))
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

    def test_a_release_its_advisories_rule_out_is_dropped_with_their_reasons(self):
        class Advisories:
            def drop_reasons(self, ref):
                return ["malicious package report MAL-1"] if ref.name == "evil" else []

        surfaces = {
            "evil": ["evil.read_csv", "evil.DataFrame"],
            "polars": ["polars.read_csv", "polars.DataFrame"],
        }
        evaluated = gate(surfaces, advisories=Advisories()).evaluate(
            SOURCE, [candidate("evil", version="1.0"), candidate("polars", version="1.0")]
        )

        assert [(c.ref.name, c.gate.passed, c.gate.drop_reasons) for c in evaluated] == [
            ("evil", False, ["malicious package report MAL-1"]),
            ("polars", True, []),
        ]

    def test_every_drop_reason_is_recorded_not_just_the_first(self):
        evaluated = gate({})._evaluate(
            SOURCE, candidate("ghost", evidence=(), label=RelationLabel.UNRELATED)
        )

        assert len(evaluated.gate.drop_reasons) == 3


class _Mapper:
    def __init__(self, proposed):
        self.proposed = proposed
        self.asked = []

    def propose(self, source, candidate, members, surface):
        self.asked.append(members)
        return self.proposed


class TestGateMapping:
    def test_a_proposed_mapping_is_verified_against_the_real_surface(self):
        mapper = _Mapper({"read_csv": "polars.scan_csv", "DataFrame": "polars.Invented"})

        evaluated = gate(
            {"polars": ["polars.scan_csv", "polars.LazyFrame"]}, mapper=mapper
        )._evaluate(SOURCE, candidate("polars"))

        # Only scan_csv exists, so coverage is 1 of 2 members.
        assert evaluated.gate.api_coverage == 0.5
        assert evaluated.gate.api_mapping == {"read_csv": "polars.scan_csv"}

    def test_a_fully_hallucinated_mapping_scores_zero(self):
        evaluated = gate(
            {"polars": ["polars.scan_csv"]}, mapper=_Mapper({"read_csv": "polars.nope"})
        )._evaluate(SOURCE, candidate("polars"))

        assert evaluated.gate.api_coverage == 0.0

    def test_members_matched_by_name_are_covered_without_asking_the_mapper(self):
        mapper = _Mapper({"DataFrame": "polars.LazyFrame"})

        evaluated = gate(
            {"polars": ["polars.read_csv", "polars.LazyFrame"]}, mapper=mapper
        )._evaluate(SOURCE, candidate("polars"))

        assert mapper.asked == [["DataFrame"]]
        assert evaluated.gate.api_coverage == 1.0
        assert evaluated.gate.api_mapping == {"DataFrame": "polars.LazyFrame"}

    def test_the_mapper_cannot_claim_a_member_it_was_not_asked_about(self):
        mapper = _Mapper({"read_csv": "polars.LazyFrame", "DataFrame": "polars.LazyFrame"})

        evaluated = gate(
            {"polars": ["polars.read_csv", "polars.LazyFrame"]}, mapper=mapper
        )._evaluate(SOURCE, candidate("polars"))

        assert evaluated.gate.api_mapping == {"DataFrame": "polars.LazyFrame"}

    def test_version_candidates_are_measured_by_name_only(self):
        mapper = _Mapper({"DataFrame": "pandas.Frame"})

        gate({"pandas": ["pandas.read_csv", "pandas.Frame"]}, mapper=mapper)._evaluate(
            SOURCE, candidate("pandas", kind="version", evidence=())
        )

        assert mapper.asked == []


class TestGateMembers:
    def test_built_in_methods_on_a_source_attribute_are_measured_as_the_attribute(self):
        """nanobot calls `litellm.model_cost.items()`; no release of litellm can list `items`."""
        surface = StubSurface(
            {"litellm": ["litellm.model_cost", "litellm.acompletion"]},
            kinds={"litellm.model_cost": "attribute"},
        )
        evaluated = AnalogicalGate(
            PYPI,
            api_surface=surface,
            source_members=["acompletion", "model_cost.items", "model_cost.keys"],
            config=RankingConfig(min_coverage=0.5),
        )._evaluate(
            PackageRef("pypi", "litellm", "1.82.6"),
            candidate("litellm", kind="version", evidence=(), version="1.96.2"),
        )

        assert evaluated.gate.api_coverage == 1.0


class _Dependencies:
    def __init__(self, by_name):
        self.by_name = by_name

    def dependency_names(self, ref):
        return self.by_name.get(ref.name, set())


class TestGateWrappers:
    SOURCE = PackageRef("pypi", "litellm", "1.82.6")

    def evaluate(self, *candidates, mapper=None, members=("acompletion",)):
        surface = {name: [f"{name.replace('-', '_')}.acompletion"] for name in ("superagentx", "openai", "litellm")}
        return AnalogicalGate(
            PYPI,
            api_surface=StubSurface(surface),
            source_members=list(members),
            dependencies=_Dependencies({"superagentx": {"litellm", "httpx"}, "openai": {"httpx"}}),
            mapper=mapper,
            config=RankingConfig(min_coverage=0.5),
        ).evaluate(self.SOURCE, list(candidates))

    def test_a_substitute_that_depends_on_the_source_library_is_dropped(self):
        """superagentx needs litellm itself: migrating to it keeps litellm in the project."""
        superagentx, openai = self.evaluate(candidate("superagentx"), candidate("openai"))

        assert superagentx.gate.drop_reasons == ["depends on litellm itself"]
        assert openai.gate.passed

    def test_a_newer_release_of_the_source_library_is_not_a_wrapper(self):
        (newer,) = self.evaluate(candidate("litellm", kind="version", evidence=(), version="1.96.2"))

        assert newer.gate.passed

    def test_a_dropped_candidate_is_not_sent_to_the_mapper(self):
        mapper = _Mapper({})

        self.evaluate(candidate("superagentx"), mapper=mapper, members=("acompletion", "model_cost"))

        assert mapper.asked == []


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
        safe = candidate("safe", features=CandidateFeatures(added_dependencies=0, scorecard_maintained=10))
        risky = candidate("risky", features=CandidateFeatures(added_dependencies=40, scorecard_maintained=0))

        ranked = SecurityScorer().rank([risky, safe])

        assert [c.ref.name for c in ranked] == ["safe", "risky"]

    def test_more_added_dependencies_increase_the_score(self):
        low = candidate("low", features=CandidateFeatures(added_dependencies=0))
        high = candidate("high", features=CandidateFeatures(added_dependencies=10))

        scores = SecurityScorer().score_all([low, high])

        assert scores[low.key] < scores[high.key]

    def test_added_dependencies_are_compared_on_a_log_scale(self):
        """One heavy candidate must not make 0 and 9 added packages look the same."""
        none = candidate("none", features=CandidateFeatures(added_dependencies=0))
        few = candidate("few", features=CandidateFeatures(added_dependencies=9))
        heavy = candidate("heavy", features=CandidateFeatures(added_dependencies=145))
        only_dependencies = RankingConfig(weights={"added_dependencies": DEFAULT_WEIGHTS["added_dependencies"]})

        scores = SecurityScorer(only_dependencies).score_all([none, few, heavy])

        assert scores[none.key] == 0.0
        assert scores[few.key] == pytest.approx(1.5 * math.log1p(9) / math.log1p(145))
        assert scores[heavy.key] == 1.5

    @pytest.mark.parametrize(
        "column", ["scorecard_maintained", "scorecard_code_review", "scorecard_security_policy"]
    )
    def test_columns_where_more_is_safer_are_inverted(self, column):
        weak = candidate("weak", features=CandidateFeatures(**{column: 1}))
        strong = candidate("strong", features=CandidateFeatures(**{column: 9}))

        scores = SecurityScorer().score_all([weak, strong])

        assert scores[strong.key] < scores[weak.key]

    def test_a_missing_column_is_neither_evidence_of_risk_nor_of_safety(self):
        unknown = candidate("unknown", features=CandidateFeatures(scorecard_maintained=None))
        known = candidate("known", features=CandidateFeatures(scorecard_maintained=5.0))

        scores = SecurityScorer().score_all([unknown, known])

        assert scores[unknown.key] == scores[known.key]

    def test_ranking_is_stable_across_repeated_calls(self):
        candidates = [
            candidate("b", features=CandidateFeatures(added_dependencies=5)),
            candidate("a", features=CandidateFeatures(added_dependencies=5)),
            candidate("c", features=CandidateFeatures(added_dependencies=1)),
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
        popular = candidate("numpy", features=CandidateFeatures(scorecard_maintained=10))
        fitting = candidate("ruamel-yaml", features=CandidateFeatures(scorecard_maintained=None))
        popular.gate.api_coverage = 0.2
        fitting.gate.api_coverage = 0.9

        ranked = SecurityScorer().rank([popular, fitting])

        assert [c.ref.name for c in ranked] == ["ruamel-yaml", "numpy"]

    def test_within_a_coverage_band_the_safer_candidate_wins(self):
        safer = candidate("safer", features=CandidateFeatures(added_dependencies=0))
        riskier = candidate("riskier", features=CandidateFeatures(added_dependencies=30))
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
            "heavy", features=CandidateFeatures(added_dependencies=100, scorecard_maintained=10)
        )
        unmaintained = candidate(
            "unmaintained", features=CandidateFeatures(added_dependencies=1, scorecard_maintained=0)
        )

        maintenance_matters = merge_ranking_config({"weights": {"added_dependencies": 0.0}})
        deps_matter = merge_ranking_config({"weights": {"scorecard_maintained": 0.0}})

        assert SecurityScorer(maintenance_matters).rank([heavy_deps, unmaintained])[0].ref.name == "heavy"
        assert SecurityScorer(deps_matter).rank([heavy_deps, unmaintained])[0].ref.name == "unmaintained"


class TestRankingConfig:
    def test_unknown_weights_are_ignored_rather_than_silently_added(self):
        config = merge_ranking_config({"weights": {"made_up_column": 3.0}})

        assert "made_up_column" not in config.weights

    def test_non_numeric_values_fall_back_to_the_default(self):
        config = merge_ranking_config({"weights": {"added_dependencies": "lots"}, "min_coverage": "half"})

        assert config.weights["added_dependencies"].weight == 1.5
        assert config.min_coverage == 0.2
