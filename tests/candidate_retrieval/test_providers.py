import json
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from candidate_retrieval.datasets.fused_pairs import FusedPairIndex, PairObservation
from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.models import (
    Evidence,
    LibrariesIoHit,
    LibraryCandidate,
    LibraryCandidateList,
    RelationLabel,
    SearchQueries,
    SemanticKeywords,
    VulnerabilityWarning,
    WebCandidate,
)
from candidate_retrieval.pipeline import CandidateRetrievalPipeline, merge_by_key
from candidate_retrieval.providers import (
    LibrariesIoProvider,
    LlmWebProvider,
    OsvVersionProvider,
    PriorProvider,
)
from candidate_retrieval.ranking import AnalogicalGate, RankingConfig, SecurityScorer
from candidate_retrieval.services.api_surface import ApiObject
from candidate_retrieval.services.libraries_io import LibrariesIoService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

PYPI = PyPIEcosystem()
SOURCE = PackageRef("pypi", "nose", "1.3.7")


def observation(target, provenance, source="nose"):
    return PairObservation("pypi", source, target, provenance)


def store(tmp_path, mode):
    return SnapshotStore(root=tmp_path, snapshot_id="s1", mode=mode)


def substitution(name, *, source, evidence_ids, label=RelationLabel.COMPETITOR, version=None):
    return LibraryCandidate(
        ref=PackageRef("pypi", name, version),
        kind="substitution",
        sources=[source],
        relation_label=label,
        evidence_ids=list(evidence_ids),
    )


class _FixedVersions:
    def __init__(self, versions):
        self._versions = versions

    def fixed_versions_after(self, ref):
        return self._versions


class _Published:
    def __init__(self, versions):
        self._versions = versions

    def stable_versions(self, name):
        return self._versions


def test_version_candidates_are_only_fixed_releases_the_registry_published_as_stable():
    # django removed 1.11.19 from PyPI and 1.7c3 is a release candidate; OSV still names both.
    osv = _FixedVersions(["1.7c3", "1.11.19", "1.11.20", "2.2.28"])
    provider = OsvVersionProvider(PYPI, osv, _Published({"1.7", "1.11.20", "2.2.28"}))

    found = provider.candidates(PackageRef("pypi", "django", "1.5.1"))

    assert [c.ref.version for c in found.candidates] == ["1.11.20", "2.2.28"]


class TestPriorProvider:
    @pytest.fixture
    def prior(self):
        return FusedPairIndex(
            [
                observation("pytest", "salm"),
                observation("pytest", "salm"),
                observation("pytest", "pymigbench"),
                observation("nose2", "salm"),
                observation("httpx", "salm", source="requests"),
            ]
        )

    def test_every_known_target_becomes_a_substitution_most_supported_first(self, prior):
        found = PriorProvider(PYPI, prior).candidates(SOURCE)

        assert [c.ref.name for c in found.candidates] == ["pytest", "nose2"]
        assert all(c.kind == "substitution" for c in found.candidates)
        assert all(c.sources == ["prior"] for c in found.candidates)
        assert all(
            c.relation_label is RelationLabel.MODERN_REPLACEMENT for c in found.candidates
        )

    def test_each_candidate_cites_one_record_per_dataset_that_saw_the_pair(self, prior):
        found = PriorProvider(PYPI, prior).candidates(SOURCE)
        evidence = {item.id: item for item in found.evidence}
        pytest_candidate = found.candidates[0]

        assert len(pytest_candidate.evidence_ids) == 2
        cited = [evidence[eid] for eid in pytest_candidate.evidence_ids]
        assert {item.url for item in cited} == {
            "https://github.com/guhaiqiao/SALMC",
            "https://github.com/ualberta-smr/PyMigBench",
        }
        assert all("3 recorded migrations" in item.snippet for item in cited)

    def test_an_unknown_source_yields_nothing(self, prior):
        found = PriorProvider(PYPI, prior).candidates(PackageRef("pypi", "flask", "2.0"))

        assert found.candidates == []
        assert found.evidence == []


def _response(payload, status_code=200):
    response = MagicMock()
    response.status_code = status_code
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    return response


def _libraries_io_responses(url, params=None):
    if url.endswith("/PyPI/nose"):
        return _response({"name": "nose", "keywords": ["test", "unittest"]})
    if params["keywords"] == "test":
        return _response(
            [
                {"name": "pytest", "platform": "Pypi", "package_manager_url": "https://pypi.org/project/pytest/"},
                {"name": "nose", "platform": "Pypi"},
            ]
        )
    return _response([{"name": "pytest", "platform": "Pypi"}, {"name": "Nose2", "platform": "Pypi"}])


class TestLibrariesIoProvider:
    @patch("candidate_retrieval.services.libraries_io.httpx.Client")
    def test_hits_for_the_sources_own_keywords_become_cited_candidates(self, client_cls, tmp_path):
        client = client_cls.return_value.__enter__.return_value
        client.get.side_effect = _libraries_io_responses
        service = LibrariesIoService(PYPI, store(tmp_path, SnapshotMode.LIVE), api_key="k")

        found = merge_by_key([LibrariesIoProvider(PYPI, service).candidates(SOURCE)])

        assert [c.ref.name for c in found.candidates] == ["pytest", "nose2"]
        pytest_candidate = found.candidates[0]
        assert pytest_candidate.sources == ["libraries_io"]
        assert pytest_candidate.relation_label is RelationLabel.COMPETITOR
        assert len(pytest_candidate.evidence_ids) == 2
        evidence = {item.id: item for item in found.evidence}
        assert evidence[pytest_candidate.evidence_ids[0]].url == "https://pypi.org/project/pytest/"

    @patch("candidate_retrieval.services.libraries_io.httpx.Client")
    def test_replay_serves_the_recorded_lookups_without_any_request(self, client_cls, tmp_path):
        client = client_cls.return_value.__enter__.return_value
        client.get.side_effect = _libraries_io_responses
        recorded = LibrariesIoProvider(
            PYPI, LibrariesIoService(PYPI, store(tmp_path, SnapshotMode.RECORD), api_key="k")
        ).candidates(SOURCE)

        client.get.reset_mock()
        client.get.side_effect = AssertionError("replay must not call the network")
        replayed = LibrariesIoProvider(
            PYPI, LibrariesIoService(PYPI, store(tmp_path, SnapshotMode.REPLAY), api_key="")
        ).candidates(SOURCE)

        assert replayed == recorded
        client.get.assert_not_called()

    @patch("candidate_retrieval.services.libraries_io.httpx.Client")
    def test_a_project_without_keywords_is_not_searched(self, client_cls, tmp_path):
        client = client_cls.return_value.__enter__.return_value
        client.get.return_value = _response({"name": "nose", "keywords": []})
        service = LibrariesIoService(PYPI, store(tmp_path, SnapshotMode.LIVE), api_key="k")

        found = LibrariesIoProvider(PYPI, service).candidates(SOURCE)

        assert found.candidates == []
        assert client.get.call_count == 1


class TestMergeByKey:
    def test_one_candidate_per_name_and_version_with_sources_and_evidence_unioned(self):
        prior = LibraryCandidateList(
            candidates=[
                substitution(
                    "pytest", source="prior", evidence_ids=["p1"],
                    label=RelationLabel.MODERN_REPLACEMENT,
                )
            ],
            evidence=[Evidence(id="p1", url="https://example.org/salm")],
        )
        libraries_io = LibraryCandidateList(
            candidates=[
                substitution("pytest", source="libraries_io", evidence_ids=["l1", "p1"]),
                substitution("pytest", source="libraries_io", evidence_ids=["l2"]),
            ],
            evidence=[
                Evidence(id="l1", url="https://pypi.org/project/pytest/"),
                Evidence(id="l2", url="https://pypi.org/project/pytest/"),
                Evidence(id="p1", url="https://example.org/salm"),
            ],
        )

        merged = merge_by_key([prior, libraries_io])

        assert len(merged.candidates) == 1
        candidate = merged.candidates[0]
        assert candidate.sources == ["prior", "libraries_io"]
        assert candidate.evidence_ids == ["p1", "l1", "l2"]
        assert candidate.relation_label is RelationLabel.MODERN_REPLACEMENT
        assert [item.id for item in merged.evidence] == ["p1", "l1", "l2"]

    def test_different_versions_of_one_library_stay_separate(self):
        versions = LibraryCandidateList(
            candidates=[
                substitution("pytest", source="osv", evidence_ids=[], version="7.0"),
                substitution("pytest", source="osv", evidence_ids=[], version="8.0"),
            ]
        )

        merged = merge_by_key([versions])

        assert [c.ref.version for c in merged.candidates] == ["7.0", "8.0"]


class _FixedProvider:
    def __init__(self, found):
        self._found = found

    def candidates(self, source):
        return self._found


class _NoFeatures:
    def annotate(self, source, candidates):
        return candidates


class _Warnings:
    def __init__(self):
        self.asked = []

    def warnings(self, ref):
        self.asked.append(ref.name)
        return [VulnerabilityWarning(id=f"CVE-{ref.name}", record_ids=[f"GHSA-{ref.name}"], status="open")]


class _Surface:
    def surface(self, ref, *, include_imported=False):
        return {f"{ref.name}.main": ApiObject(f"{ref.name}.main", "function")}


class _Releases:
    def __init__(self, latest=None):
        self._latest = latest or {}

    def latest_version(self, name):
        return self._latest.get(name)


def _pipeline(*providers, releases=None, config=None, advisories=None):
    config = config or RankingConfig(min_coverage=0.2)
    return CandidateRetrievalPipeline(
        providers=list(providers),
        releases=releases or _Releases(),
        gate=AnalogicalGate(PYPI, api_surface=_Surface(), source_members=["main"], config=config),
        features=_NoFeatures(),
        ranker=SecurityScorer(config),
        advisories=advisories or _Warnings(),
    )


class TestPipelineRun:
    def test_returns_the_evidence_its_kept_candidates_cite(self):
        found = LibraryCandidateList(
            candidates=[
                substitution("pytest", source="prior", evidence_ids=["p1"]),
                substitution("uncited", source="prior", evidence_ids=[]),
            ],
            evidence=[
                Evidence(id="p1", url="https://example.org/salm"),
                Evidence(id="unused", url="https://example.org/other"),
            ],
        )
        result = _pipeline(_FixedProvider(found)).run(SOURCE)

        assert [c.ref.name for c in result.candidates] == ["pytest"]
        assert [item.id for item in result.evidence] == ["p1"]

    def test_only_the_returned_candidates_carry_advisory_warnings(self):
        found = LibraryCandidateList(
            candidates=[
                substitution("pytest", source="prior", evidence_ids=["p1"]),
                substitution("ward", source="prior", evidence_ids=["p2"]),
            ]
        )
        advisories = _Warnings()

        result = _pipeline(_FixedProvider(found), advisories=advisories).run(SOURCE, top_k=1)

        assert [(c.ref.name, [w.id for w in c.warnings]) for c in result.candidates] == [
            ("pytest", ["CVE-pytest"])
        ]
        assert advisories.asked == ["pytest"]

    def test_the_trace_keeps_dropped_candidates_with_their_reasons(self):
        found = LibraryCandidateList(
            candidates=[substitution("uncited", source="prior", evidence_ids=[])]
        )
        trace = _pipeline(_FixedProvider(found)).trace(SOURCE)

        assert trace.ranked == []
        assert trace.evaluated[0].gate.drop_reasons == ["no supporting evidence"]

    def test_unpinned_substitutes_get_their_latest_release_before_merging(self):
        prior = LibraryCandidateList(
            candidates=[
                substitution("httpx", source="prior", evidence_ids=["p1"]),
                substitution("unittest", source="prior", evidence_ids=["p2"]),
            ]
        )
        web = LibraryCandidateList(
            candidates=[substitution("httpx", source="web", evidence_ids=["d1"], version="0.28.1")]
        )
        versions = LibraryCandidateList(
            candidates=[
                LibraryCandidate(
                    ref=PackageRef("pypi", "nose", "1.3.8"), kind="version", sources=["osv"]
                )
            ]
        )
        pipeline = _pipeline(
            _FixedProvider(versions),
            _FixedProvider(prior),
            _FixedProvider(web),
            releases=_Releases({"httpx": "0.28.1", "nose": "9.9"}),
        )

        generated = pipeline.trace(SOURCE).generated.candidates

        assert [(c.ref.name, c.ref.version, c.sources) for c in generated] == [
            ("nose", "1.3.8", ["osv"]),
            ("httpx", "0.28.1", ["prior", "web"]),
            ("unittest", None, ["prior"]),
        ]


def test_the_llm_provider_feeds_its_keywords_to_libraries_io_and_web_discovery(monkeypatch):
    import candidate_retrieval.graph.keyword_extractor as keyword_extractor
    import candidate_retrieval.providers as providers
    import candidate_retrieval.run as run

    semantic = SemanticKeywords(keywords=["testing"], capabilities=["runs tests"])
    queries = SearchQueries(queries=["nose alternatives"])
    hits = [LibrariesIoHit(name="pytest")]
    monkeypatch.setattr(keyword_extractor, "extract_keywords", lambda *a, **k: (semantic, queries))
    monkeypatch.setattr(
        providers, "search_libraries", lambda keywords, **k: hits if keywords == ["testing"] else []
    )

    def discover(ecosystem, name, version, search_queries, libraries_io_hits, **kwargs):
        assert (search_queries, libraries_io_hits) == (queries, hits)
        assert kwargs["capabilities"] == ["runs tests"]
        return [
            WebCandidate(name="pytest", relation_label=RelationLabel.MODERN_REPLACEMENT, evidence_ids=["d1"]),
            WebCandidate(name="nose", evidence_ids=["d2"]),
        ]

    monkeypatch.setattr(run, "discover_web_candidates", discover)
    provider = LlmWebProvider(
        PYPI, codeql_rows=[], top_k=10, known_evidence_ids=None, callbacks=[]
    )

    found = provider.candidates(SOURCE)

    assert [(c.ref.name, c.sources, c.evidence_ids) for c in found.candidates] == [
        ("pytest", ["web"], ["d1"])
    ]
    assert provider.semantic == semantic


def test_building_the_default_pipeline_never_imports_the_llm_path(tmp_path):
    script = f"""
import json, sys
from pathlib import Path
from candidate_retrieval.datasets import FusedPairIndex
from candidate_retrieval.ecosystems import PyPIEcosystem
from candidate_retrieval.main import build_pipeline
from candidate_retrieval.ranking import RankingConfig
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

build_pipeline(
    PyPIEcosystem(),
    SnapshotStore(root=Path({str(tmp_path)!r}), snapshot_id="s1", mode=SnapshotMode.REPLAY),
    prior=FusedPairIndex(),
    source_members=[],
    config=RankingConfig(),
)
print(json.dumps(sorted(
    name for name in sys.modules
    if name.startswith(("candidate_retrieval.graph", "candidate_retrieval.run"))
)))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )

    assert json.loads(completed.stdout.strip().splitlines()[-1]) == []
