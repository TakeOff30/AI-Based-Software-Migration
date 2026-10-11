import pytest

from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.evaluate import (
    gold_outcome,
    latest_before,
    pinned_version,
    security_delta,
    summarize,
)
from candidate_retrieval.models import (
    CandidateFeatures,
    GateResult,
    LibraryCandidate,
    LibraryCandidateList,
)
from candidate_retrieval.pipeline import PipelineTrace


def candidate(name, *, sources=("prior",), passed=True, reasons=(), coverage=0.5, version="1.0"):
    return LibraryCandidate(
        ref=PackageRef("pypi", name, version),
        kind="substitution",
        sources=list(sources),
        evidence_ids=["e1"],
        gate=GateResult(passed=passed, drop_reasons=list(reasons), api_coverage=coverage),
    )


def trace(generated, evaluated, ranked):
    return PipelineTrace(
        generated=LibraryCandidateList(candidates=generated), evaluated=evaluated, ranked=ranked
    )


class TestGoldOutcome:
    def test_a_kept_gold_target_reports_its_providers_and_rank(self):
        httpx = candidate("httpx", sources=["prior", "libraries_io"])
        other = candidate("aiohttp")

        outcome = gold_outcome(trace([other, httpx], [other, httpx], [other, httpx]), "httpx")

        assert outcome == {
            "generated": True,
            "providers": ["prior", "libraries_io"],
            "kept": True,
            "drop_reasons": [],
            "api_coverage": 0.5,
            "rank": 2,
        }

    def test_a_gate_loss_carries_the_drop_reasons(self):
        dropped = candidate("httpx", passed=False, reasons=["API coverage 0.10 below 0.20"], coverage=0.1)

        outcome = gold_outcome(trace([candidate("httpx")], [dropped], []), "httpx")

        assert outcome["generated"] and not outcome["kept"]
        assert outcome["drop_reasons"] == ["API coverage 0.10 below 0.20"]
        assert outcome["rank"] is None

    def test_a_target_never_generated_is_a_discovery_miss(self):
        outcome = gold_outcome(trace([], [], []), "httpx")

        assert outcome["generated"] is False
        assert outcome["providers"] == []


class TestSecurityDelta:
    def test_safer_means_better_somewhere_and_worse_nowhere(self):
        source = CandidateFeatures(scorecard_maintained=0.0, scorecard_code_review=4.0)
        top = CandidateFeatures(scorecard_maintained=10.0, scorecard_code_review=4.0)

        result = security_delta(source, top)

        assert result["verdict"] == "safer"
        assert result["deltas"]["scorecard_maintained"] == 10
        assert result["deltas"]["scorecard_code_review"] == 0

    def test_a_worse_check_is_worse_even_when_another_improves(self):
        source = CandidateFeatures(scorecard_maintained=0.0, scorecard_code_review=8.0)
        top = CandidateFeatures(scorecard_maintained=10.0, scorecard_code_review=3.0)

        assert security_delta(source, top)["verdict"] == "worse"

    def test_a_missing_scorecard_is_not_compared(self):
        source = CandidateFeatures(scorecard_security_policy=None)
        top = CandidateFeatures(scorecard_security_policy=10.0)

        result = security_delta(source, top)

        assert result["deltas"]["scorecard_security_policy"] is None
        assert result["verdict"] == "no_change"


def row(config, *, generated, kept, providers=(), reasons=(), verdict="safer", top_kind="version",
        libraries_io=(0, 0)):
    return {
        "config": config,
        "gold": {
            "generated": generated,
            "kept": kept,
            "providers": list(providers),
            "drop_reasons": list(reasons),
        },
        "generated_by_provider": {"libraries_io": libraries_io[0]},
        "kept_by_provider": {"libraries_io": libraries_io[1]},
        "security": {"verdict": verdict},
        "top_pick": {"kind": top_kind},
    }


def test_summarize_reports_recall_gate_losses_and_outcomes_per_configuration():
    rows = [
        row("A", generated=True, kept=True, providers=["prior"], libraries_io=(10, 1)),
        row("A", generated=True, kept=False, providers=["prior"], reasons=["API coverage 0.00 below 0.20"]),
        row("A", generated=False, kept=False, verdict="worse", top_kind="substitution", libraries_io=(5, 0)),
        row("B", generated=False, kept=False),
    ]

    summary = summarize(rows)

    a = summary["A"]
    assert a["runs"] == 3
    assert a["discovery_recall"] == pytest.approx(2 / 3)
    assert a["gate_recall"] == pytest.approx(1 / 3)
    assert a["kept_given_generated"] == pytest.approx(1 / 2)
    assert a["gold_drop_reasons"] == {"API coverage below min_coverage": 1}
    assert a["gold_providers"] == {"prior": 2}
    assert a["libraries_io"] == {"generated": 15, "kept": 1}
    assert a["outcomes"] == {"version/safer": 2, "substitution/worse": 1}
    assert summary["B"]["discovery_recall"] == 0


class TestSourceVersion:
    def test_reads_an_exact_pin_from_requirements_and_setup_files(self, tmp_path):
        (tmp_path / "requirements-dev.txt").write_text(
            "pytest==7.0\nPyYAML[extra] == 5.4.1\nruamel.yaml==0.17.21\n"
        )
        (tmp_path / "setup.py").write_text("install_requires=['requests>=2', 'aiohttp==3.8.1']\n")

        assert pinned_version(tmp_path, "pyyaml") == "5.4.1"
        assert pinned_version(tmp_path, "ruamel-yaml") == "0.17.21"
        assert pinned_version(tmp_path, "aiohttp") == "3.8.1"
        assert pinned_version(tmp_path, "requests") is None

    def test_a_longer_name_sharing_the_prefix_is_not_a_pin(self, tmp_path):
        (tmp_path / "requirements.txt").write_text("flask-cors==3.0\n")

        assert pinned_version(tmp_path, "flask") is None

    def test_latest_before_takes_the_highest_final_release_published_before_the_commit(self):
        released = {
            "1.4.0": "2022-01-01T00:00:00Z",
            "1.5.0": "2022-09-01T00:00:00Z",
            "1.6.0rc1": "2022-12-01T00:00:00Z",
            "1.4.4": "2023-01-01T00:00:00Z",
            "2.0.0": "2023-04-01T00:00:00Z",
        }

        assert latest_before(released, "2023-02-01T10:00:00+01:00") == "1.5.0"
        assert latest_before(released, "2021-01-01T00:00:00Z") is None
