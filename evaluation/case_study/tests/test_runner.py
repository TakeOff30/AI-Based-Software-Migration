"""The runner writes every artifact even when the pipeline fails, and labels why it stopped."""

import json
import subprocess
from pathlib import Path

import pytest

from candidate_retrieval.snapshot import SnapshotMode
from evaluation.case_study import runner as runner_module
from evaluation.case_study.runner import CaseStudyRunner, RunnerSettings, StateUpdateWriter, termination_reason
from evaluation.case_study.scoring import UsageRow
from evaluation.case_study.study import Journal
from evaluation.case_study.subject import Subject, SubjectMeasurement
from models import PipelineOutcome, ValidationReport


def _report(next_action: str, abort_reason: str | None = None, iteration: int = 0) -> ValidationReport:
    return ValidationReport(
        all_passed=next_action == "success", failures=[], total_tests=1, passed_tests=1, failed_tests=0,
        next_action=next_action, iteration=iteration, abort_reason=abort_reason, raw_output="1 passed",
    )


def test_termination_reason_labels():
    ok = PipelineOutcome(validation_report=_report("success"), duration_seconds=1)
    capped = PipelineOutcome(validation_report=_report("abort", "Maximum validation iterations (5) reached"), duration_seconds=1)
    gave_up = PipelineOutcome(validation_report=_report("abort", "convergence stall"), duration_seconds=1)

    assert termination_reason(ok, None, test_timed_out=False) == "success"
    assert termination_reason(capped, None, test_timed_out=False) == "max_retries"
    assert termination_reason(gave_up, None, test_timed_out=False) == "validator_abort"
    assert termination_reason(gave_up, None, test_timed_out=True) == "test_timeout"
    assert termination_reason(None, RuntimeError("Recursion limit of 48 reached"), test_timed_out=False) == "recursion_limit"
    assert termination_reason(None, TimeoutError("read timed out"), test_timed_out=False) == "llm_timeout"
    assert termination_reason(None, ValueError("x"), test_timed_out=False) == "harness_error"
    assert termination_reason(None, None, test_timed_out=False) == "harness_error"


def test_state_update_writer_keeps_test_outputs_and_manifest(tmp_path: Path):
    writer = StateUpdateWriter(tmp_path)
    writer("baseline_tests", {"baseline_test_report": {"raw_output": "2 failed", "timed_out": False}})
    writer("retrieve_code", {"occurrence_manifest": {"search_summary": "s", "occurrences": [{"file_path": "/t/a.py", "line_start": 1, "line_end": 1}]}})
    writer("validate_migration", {"validation_report": _report("retry", iteration=0)})
    writer("validate_migration", {"validation_report": _report("success", iteration=1)})

    assert writer.baseline_output == "2 failed"
    assert sorted(writer.validation_outputs) == [1, 2]
    assert writer.manifest_rows[0]["file_path"] == "/t/a.py"
    assert len((tmp_path / "state_updates.jsonl").read_text().splitlines()) == 4


def _local_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "upstream" / "acme" / "app"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "client.py").write_text("import requests\n\ndef fetch(u):\n    return requests.get(u)\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def _subject(tmp_path: Path, repo: Path) -> tuple[Subject, Path]:
    sboms = tmp_path / "subjects"
    sboms.mkdir()
    for name, version in (("source", "2.31.0"), ("target", "0.27.0")):
        pkg = "requests" if name == "source" else "httpx"
        (sboms / f"{name}.json").write_text(json.dumps({"components": [{"name": pkg, "version": version}]}))
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    path = sboms / "cs_local.toml"
    path.write_text(f'''
id = "cs_local"
repo_url = "{repo}"
base_commit = "{sha}"
ecosystem = "pypi"
[migration]
migration_type = "substitution"
migration_kind = "substitution"
outgoing = ["requests"]
sbom_source = "source.json"
sbom_target = "target.json"
source_library = "requests"
target_library = "httpx"
[build]
test_command = "true"
''')
    return Subject.load(path), path


def _fake_pipeline_factory(edit: bool, fail: bool = False):
    def pipeline(spec, *, callbacks, on_update):
        on_update("baseline_tests", {"baseline_test_report": {"raw_output": "1 failed", "timed_out": False}})
        target = Path(spec.target_repo_path)
        on_update("retrieve_code", {"occurrence_manifest": {"search_summary": "s", "occurrences": [
            {"file_path": str(target / "pkg" / "client.py"), "line_start": 4, "line_end": 4, "package_name": "requests", "api_call": "get"}]}})
        if edit:
            (target / "pkg" / "client.py").write_text("import httpx\n\ndef fetch(u):\n    return httpx.get(u)\n", encoding="utf-8")
        if fail:
            raise RuntimeError("provider exploded")
        on_update("validate_migration", {"validation_report": _report("success")})
        return PipelineOutcome(validation_report=_report("success"), duration_seconds=1.0)

    return pipeline


@pytest.fixture
def harness(tmp_path: Path, monkeypatch):
    repo = _local_repo(tmp_path)
    subject, subject_path = _subject(tmp_path, repo)
    rows_by_call = {"n": 0}

    def fake_codeql(repo_root, ecosystem, prefixes, output_dir):
        # First call = pre-migration tree (one hit); later calls scan the migrated tree.
        rows_by_call["n"] += 1
        text = (Path(repo_root) / "pkg" / "client.py").read_text()
        return [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")] if "requests" in text else []

    monkeypatch.setattr(runner_module, "codeql_usage_rows", fake_codeql)
    monkeypatch.setattr(runner_module, "generate_sbom", lambda repo_dir, output: False)
    settings = RunnerSettings(
        study_dir=tmp_path / "study", workspace_dir=tmp_path / "ws", snapshot_dir=tmp_path / "snap",
        snapshot_id="t", snapshot_mode=SnapshotMode.LIVE, model="fake",
    )
    return subject, subject_path, settings, Journal(tmp_path / "study")


def test_successful_run_writes_every_artifact_and_scores(harness):
    subject, subject_path, settings, journal = harness
    settings.pipeline = _fake_pipeline_factory(edit=True)
    runner = CaseStudyRunner(settings, journal)

    measurement, rows, tier = runner.prepare(subject, subject_path)
    assert (measurement.files_total, measurement.r_size, tier) == (1, 1, "easy")
    assert subject_path.with_suffix(".measured.json").exists()

    record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)
    run_dir = settings.study_dir / "cs_local" / "rep1"
    for name in ("run.json", "trace.jsonl", "state_updates.jsonl", "baseline_tests.txt", "test_output_iter1.txt",
                 "manifest.json", "agent.diff", "R_pre.csv", "R_post.csv", "outcome.json"):
        assert (run_dir / name).exists(), name
    outcome = json.loads((run_dir / "outcome.json").read_text())
    assert record["termination_reason"] == "success" and record["iterations"] == 1
    assert outcome["call_site_recall"] == 1.0 and outcome["residual_refs"] == 0 and outcome["landed"] is True
    assert outcome["manifest_recall"] == 1.0 and outcome["attribution"] == "none"
    assert "httpx" in (run_dir / "agent.diff").read_text()
    assert record["sbom_note"].startswith("trivy not installed")

    with pytest.raises(FileExistsError):
        runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)


def test_crashing_pipeline_still_leaves_artifacts_and_a_reason(harness):
    subject, subject_path, settings, journal = harness
    settings.pipeline = _fake_pipeline_factory(edit=False, fail=True)
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)
    run_dir = settings.study_dir / "cs_local" / "rep1"

    assert record["termination_reason"] == "harness_error"
    assert "provider exploded" in record["error"]
    assert (run_dir / "error.txt").exists() and (run_dir / "outcome.json").exists()
    outcome = json.loads((run_dir / "outcome.json").read_text())
    assert outcome["tests_pass"] is False and outcome["residual_refs"] == 1 and outcome["attribution"] == "migrator"
    events = [json.loads(l)["event"] for l in (settings.study_dir / "journal.jsonl").read_text().splitlines()]
    assert events == ["measured", "run_started", "run_finished"]
