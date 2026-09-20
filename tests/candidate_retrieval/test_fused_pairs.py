import json
from pathlib import Path

import pytest

from candidate_retrieval.datasets.fused_pairs import FusedPairIndex, PairObservation
from candidate_retrieval.datasets.sources import (
    load_migration_helper,
    load_pymigbench,
    load_salm,
)

SALM_CSV = """repo_name,commit_sha,time_stamp,add_lib,rem_lib,commit_message,pattern,possible_reason,num,domain
a/b,sha1,2016-04-01 07:39:29,httpx,requests,"Replace requests with httpx",httpx requests,"reason",16,HTTP
a/c,sha2,2018-01-02 00:00:00,httpx,requests,"multi
line message, with comma",httpx requests,"r",4,HTTP
d/e,sha3,2020-05-05 00:00:00,Scikit_Learn,sklearn-contrib,"swap",x y,"r",1,ML
f/g,sha4,2021-01-01 00:00:00,,requests,"no target",x y,"r",1,HTTP
"""

MIGRATION_HELPER_CSV = """fromLib,toLib,ruleCount,isPossible,isConfirmed
log4j:log4j,ch.qos.logback:logback-core,7,TRUE,TRUE
antlr:antlr,org.antlr:antlr-runtime,4,TRUE,TRUE
junit:junit,org.testng:testng,2,TRUE,FALSE
broken-coordinate,org.testng:testng,1,TRUE,TRUE
"""

PYMIGBENCH_YAML = """repo: icrar/ngas
commit: fa8b714c
source: pyfits
target: astropy
domain: Scientific
files: []
"""


@pytest.fixture
def salm_root(tmp_path: Path) -> Path:
    root = tmp_path / "salmc"
    (root / "migration").mkdir(parents=True)
    (root / "migration" / "python_migration.csv").write_text(SALM_CSV, encoding="utf-8")
    return root


@pytest.fixture
def helper_root(tmp_path: Path) -> Path:
    root = tmp_path / "migrationhelper"
    (root / "evaluation").mkdir(parents=True)
    (root / "evaluation" / "ground-truth.csv").write_text(
        MIGRATION_HELPER_CSV, encoding="utf-8"
    )
    return root


@pytest.fixture
def pymigbench_root(tmp_path: Path) -> Path:
    root = tmp_path / "pymigbench"
    (root / "data" / "migration").mkdir(parents=True)
    (root / "data" / "migration" / "pyfits__astropy__x.yaml").write_text(
        PYMIGBENCH_YAML, encoding="utf-8"
    )
    return root


class TestSalmLoader:
    def test_reads_direction_as_removed_then_added(self, salm_root):
        observations = list(load_salm(salm_root, "pypi"))

        pairs = {(o.source, o.target) for o in observations}
        assert ("requests", "httpx") in pairs

    def test_survives_multiline_quoted_commit_messages(self, salm_root):
        observations = list(load_salm(salm_root, "pypi"))

        requests_to_httpx = [
            o for o in observations if (o.source, o.target) == ("requests", "httpx")
        ]
        assert len(requests_to_httpx) == 2

    def test_canonicalises_names_for_the_ecosystem(self, salm_root):
        observations = list(load_salm(salm_root, "pypi"))

        assert ("sklearn-contrib", "scikit-learn") in {
            (o.source, o.target) for o in observations
        }

    def test_rows_missing_a_side_are_skipped(self, salm_root):
        assert all(o.source and o.target for o in load_salm(salm_root, "pypi"))

    def test_carries_provenance_and_a_timestamp(self, salm_root):
        first = next(iter(load_salm(salm_root, "pypi")))

        assert first.provenance == "salm"
        assert first.observed_at.startswith("2016-")


class TestMigrationHelperLoader:
    def test_loads_confirmed_maven_rules(self, helper_root):
        observations = list(load_migration_helper(helper_root))

        assert ("log4j:log4j", "ch.qos.logback:logback-core") in {
            (o.source, o.target) for o in observations
        }

    def test_rule_count_becomes_repeated_observations(self, helper_root):
        observations = [
            o
            for o in load_migration_helper(helper_root)
            if o.source == "log4j:log4j"
        ]

        assert len(observations) == 7

    def test_unconfirmed_rules_are_excluded_by_default(self, helper_root):
        sources = {o.source for o in load_migration_helper(helper_root)}

        assert "junit:junit" not in sources

    def test_unconfirmed_rules_can_be_included(self, helper_root):
        sources = {o.source for o in load_migration_helper(helper_root, confirmed_only=False)}

        assert "junit:junit" in sources

    def test_rows_the_ecosystem_cannot_parse_are_skipped(self, helper_root):
        sources = {o.source for o in load_migration_helper(helper_root)}

        assert "broken-coordinate" not in sources


class TestPyMigBenchLoader:
    def test_reads_source_and_target_from_yaml(self, pymigbench_root):
        observations = list(load_pymigbench(pymigbench_root))

        assert [(o.source, o.target) for o in observations] == [("pyfits", "astropy")]
        assert observations[0].provenance == "pymigbench"


class TestFusedIndex:
    def observations(self):
        return [
            PairObservation("pypi", "requests", "httpx", "salm", "2016-04-01"),
            PairObservation("pypi", "requests", "httpx", "salm", "2018-01-02"),
            PairObservation("pypi", "requests", "httpx", "pymigbench", "2020-01-01"),
            PairObservation("pypi", "requests", "aiohttp", "salm", "2019-01-01"),
            PairObservation("maven", "log4j:log4j", "ch.qos.logback:logback-core", "migrationhelper", None),
        ]

    def test_support_counts_every_observation(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.support("pypi", "requests", "httpx") == 3
        assert index.support("pypi", "requests", "aiohttp") == 1

    def test_unknown_pairs_have_zero_support(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.support("pypi", "requests", "never-seen") == 0
        assert index.support("pypi", "unknown-source", "httpx") == 0

    def test_direction_matters(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.support("pypi", "httpx", "requests") == 0

    def test_ecosystems_do_not_bleed_into_each_other(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.support("maven", "requests", "httpx") == 0
        assert index.support("maven", "log4j:log4j", "ch.qos.logback:logback-core") == 1

    def test_records_which_datasets_contributed(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.provenance("pypi", "requests", "httpx") == ["pymigbench", "salm"]

    def test_targets_are_ranked_by_support(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.targets("pypi", "requests") == {"httpx": 3, "aiohttp": 1}

    def test_sources_and_targets_are_enumerable_for_corpus_building(self):
        index = FusedPairIndex.from_observations(self.observations())

        assert index.sources("pypi") == {"requests"}
        assert index.targets_in("pypi") == {"httpx", "aiohttp"}


class TestSplits:
    def index(self):
        return FusedPairIndex.from_observations(
            [
                PairObservation("pypi", "requests", "httpx", "salm", "2016-04-01"),
                PairObservation("pypi", "requests", "aiohttp", "salm", "2021-06-01"),
                PairObservation("pypi", "pyfits", "astropy", "pymigbench", "2019-01-01"),
            ]
        )

    def test_holdout_removes_named_pairs_so_they_become_cold_start(self):
        held = self.index().holdout([("pypi", "requests", "httpx")])

        assert held.support("pypi", "requests", "httpx") == 0
        assert held.support("pypi", "requests", "aiohttp") == 1

    def test_holdout_by_provenance_removes_a_whole_dataset(self):
        mit_only = self.index().without_provenance({"pymigbench"})

        assert mit_only.support("pypi", "pyfits", "astropy") == 0
        assert mit_only.support("pypi", "requests", "httpx") == 1

    def test_temporal_split_keeps_only_earlier_observations(self):
        early = self.index().before("2020-01-01")

        assert early.support("pypi", "requests", "httpx") == 1
        assert early.support("pypi", "requests", "aiohttp") == 0

    def test_observations_without_a_date_survive_a_temporal_split(self):
        index = FusedPairIndex.from_observations(
            [PairObservation("maven", "a:b", "c:d", "migrationhelper", None)]
        )

        assert index.before("2020-01-01").support("maven", "a:b", "c:d") == 1


class TestPersistence:
    def test_round_trips_through_disk(self, tmp_path):
        index = FusedPairIndex.from_observations(
            [
                PairObservation("pypi", "requests", "httpx", "salm", "2016-04-01"),
                PairObservation("pypi", "requests", "httpx", "pymigbench", "2020-01-01"),
            ]
        )
        path = index.save(tmp_path / "prior.json")

        reloaded = FusedPairIndex.load(path)

        assert reloaded.support("pypi", "requests", "httpx") == 2
        assert reloaded.provenance("pypi", "requests", "httpx") == ["pymigbench", "salm"]

    def test_saved_file_records_how_it_was_built(self, tmp_path):
        index = FusedPairIndex.from_observations(
            [PairObservation("pypi", "a", "b", "salm", "2016-04-01")]
        )
        path = index.save(tmp_path / "prior.json", provenance_shas={"salm": "abc123"})

        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["provenance_shas"] == {"salm": "abc123"}
        assert payload["stats"]["pairs"] == 1


class TestImportMap:
    def test_prefers_the_root_matching_the_distribution_name(self, tmp_path: Path):
        from candidate_retrieval.datasets import load_package_to_import

        path = tmp_path / "p2i.csv"
        path.write_text(
            "package,import\n"
            "atomiclong,_cffi__x50e71d72xf96f5519\n"
            "atomiclong,atomiclong\n"
            "beautifulsoup4,bs4\n",
            encoding="utf-8",
        )

        mapping = load_package_to_import(path)

        assert mapping["atomiclong"] == "atomiclong"
        assert mapping["beautifulsoup4"] == "bs4"

    def test_canonicalises_the_distribution_key(self, tmp_path: Path):
        from candidate_retrieval.datasets import load_package_to_import

        path = tmp_path / "p2i.csv"
        path.write_text("package,import\nScikit_Learn,sklearn\n", encoding="utf-8")

        assert load_package_to_import(path)["scikit-learn"] == "sklearn"

    def test_a_missing_file_yields_an_empty_map_not_a_crash(self, tmp_path: Path):
        from candidate_retrieval.datasets import load_package_to_import

        assert load_package_to_import(tmp_path / "nope.csv") == {}


class TestEcosystemUsesTheImportMap:
    def test_a_mapped_distribution_wins_over_the_static_table(self):
        from candidate_retrieval.ecosystems import PyPIEcosystem

        eco = PyPIEcosystem(import_map={"some-package": "somepkg_root"})

        assert eco.code_prefixes(eco.ref("some-package")) == ["somepkg_root"]

    def test_unmapped_distributions_fall_back_to_the_static_table(self):
        from candidate_retrieval.ecosystems import PyPIEcosystem

        eco = PyPIEcosystem(import_map={"other": "x"})

        assert eco.code_prefixes(eco.ref("beautifulsoup4")) == ["bs4"]
