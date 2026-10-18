"""The runner writes every artifact even when the pipeline fails, and labels why it stopped."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from uuid import uuid4

from candidate_retrieval.snapshot import SnapshotMode
from evaluation.case_study import runner as runner_module
from graph.target_library_node import TargetInspectionError
from evaluation.case_study.runner import CaseStudyRunner, RunnerSettings, StateUpdateWriter, termination_reason
from evaluation.case_study.scoring import UsageRow
from evaluation.case_study.study import Journal
from evaluation.case_study.subject import Subject, SubjectMeasurement
from evaluation.case_study.trace import TraceCallbackHandler
from models import CodeOccurrence, MigrationOutcome, OccurrenceManifest, PipelineOutcome


def _outcome(status: str = "success", budget: str | None = None, manifest: OccurrenceManifest | None = None) -> PipelineOutcome:
    return PipelineOutcome(
        outcome=MigrationOutcome(
            status=status, tests_passed=status == "success", wave=1, reviewer_rounds=1, fixer_iterations=1,
            llm_calls=7, budget_exceeded=budget, abort_reason=None if status == "success" else "stopped",
        ),
        occurrence_manifest=manifest,
        duration_seconds=1.0,
    )


def test_termination_reason_labels():
    assert termination_reason(_outcome(), None, test_timed_out=False) == "success"
    assert termination_reason(_outcome("abort", "fixer_iterations"), None, test_timed_out=False) == "max_retries"
    assert termination_reason(_outcome("abort", "llm_calls"), None, test_timed_out=False) == "llm_budget"
    assert termination_reason(_outcome("abort"), None, test_timed_out=False) == "pipeline_abort"
    stalled = _outcome("abort")
    stalled.outcome.stop_reason = "no_progress"
    assert termination_reason(stalled, None, test_timed_out=False) == "no_progress"
    stalled.outcome.stop_reason = "cli_timeout"
    assert termination_reason(stalled, None, test_timed_out=False) == "cli_timeout"
    recursed = _outcome("abort")
    recursed.outcome.abort_reason = "Orchestrator recursion limit reached: Recursion limit of 64 reached"
    assert termination_reason(recursed, None, test_timed_out=False) == "recursion_limit"
    assert termination_reason(_outcome("abort"), None, test_timed_out=True) == "test_timeout"
    assert termination_reason(None, RuntimeError("Recursion limit of 48 reached"), test_timed_out=False) == "recursion_limit"
    assert termination_reason(None, TargetInspectionError("no surface"), test_timed_out=False) == "infra_fail"
    assert termination_reason(None, TimeoutError("read timed out"), test_timed_out=False) == "llm_timeout"
    import ollama

    quota = ollama.ResponseError("You reached the Free usage limit", 429)
    assert termination_reason(None, quota, test_timed_out=False) == "llm_unavailable"
    assert termination_reason(None, ValueError("x"), test_timed_out=False) == "harness_error"
    assert termination_reason(PipelineOutcome(outcome=None), None, test_timed_out=False) == "harness_error"


def test_state_update_writer_keeps_the_baseline_test_result(tmp_path: Path):
    writer = StateUpdateWriter(tmp_path)
    writer("baseline_tests", {"blackboard": {"baseline": {"status": "success", "passed": True, "raw_output_tail": "12 passed"}}})
    writer("deep_orchestrator", {"blackboard": {"baseline": {"raw_output_tail": "ignored"}}, "outcome": {"status": "success"}})

    assert writer.baseline_output == "12 passed" and writer.baseline_timed_out is False
    assert len((tmp_path / "state_updates.jsonl").read_text().splitlines()) == 2


def test_a_timed_out_baseline_is_flagged(tmp_path: Path):
    writer = StateUpdateWriter(tmp_path)
    writer("baseline_tests", {"blackboard": {"baseline": {"status": "success", "passed": False,
                                                          "raw_output_tail": "Test run timed out after 900s"}}})
    assert writer.baseline_timed_out is True


def _local_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "upstream" / "acme" / "app"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "client.py").write_text("import requests\n\ndef fetch(u):\n    return requests.get(u)\n", encoding="utf-8")
    (repo / "deps.txt").write_text("requests 2.31.0\n", encoding="utf-8")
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
source_libraries = ["requests"]
target_libraries = ["httpx"]
[build]
test_command = "echo 1 passed"
''')
    return Subject.load(path), path


def _fake_pipeline_factory(edit: bool, fail: bool = False, captured: dict | None = None):
    """Behaves like the orchestrator towards the harness: a baseline update, one fixer
    round seen through the trace callbacks, an edit, and an outcome with its manifest."""

    def pipeline(spec, *, callbacks, on_update):
        if captured is not None:
            captured["spec"] = spec
        on_update("baseline_tests", {"blackboard": {"baseline": {"status": "success", "passed": True, "raw_output_tail": "1 passed"}}})
        tracer = next(c for c in callbacks if isinstance(c, TraceCallbackHandler))
        target = Path(spec.target_repo_path)
        fixer, reviewer = uuid4(), uuid4()
        tracer.on_tool_start({"name": "run_fixer"}, "{}", run_id=fixer, name="run_fixer")
        if edit:
            (target / "pkg" / "client.py").write_text("import httpx\n\ndef fetch(u):\n    return httpx.get(u)\n", encoding="utf-8")
        tracer.on_tool_end("{}", run_id=fixer)
        if fail:
            raise RuntimeError("provider exploded")
        tracer.on_tool_start({"name": "run_patch_reviewer"}, "{}", run_id=reviewer, name="run_patch_reviewer")
        tracer.on_tool_end(json.dumps({"validation": {"tests_ran": True, "passed": True, "total_tests": 1,
                                                       "failed_tests": [], "output_tail": "1 passed"}}), run_id=reviewer)
        manifest = OccurrenceManifest(empty=False, search_summary="s", coverage="complete", occurrences=[
            CodeOccurrence(file_path=str(target / "pkg" / "client.py"), line_start=4, line_end=4, snippet="",
                           package_name="requests", api_call="get")])
        return _outcome("success", manifest=manifest)

    return pipeline


@pytest.fixture
def harness(tmp_path: Path, monkeypatch):
    repo = _local_repo(tmp_path)
    subject, subject_path = _subject(tmp_path, repo)
    rows_by_call = {"n": 0}

    def fake_codeql(repo_root, ecosystem, prefixes, output_dir, **_):
        # First call = pre-migration tree (one hit); later calls scan the migrated tree.
        rows_by_call["n"] += 1
        text = (Path(repo_root) / "pkg" / "client.py").read_text()
        return [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")] if "requests" in text else []

    monkeypatch.setattr(runner_module, "codeql_usage_rows", fake_codeql)
    monkeypatch.setattr(runner_module, "generate_sbom", lambda repo_dir, output: False)
    settings = RunnerSettings(
        study_dir=tmp_path / "study", workspace_dir=tmp_path / "ws", snapshot_dir=tmp_path / "snap",
        snapshot_id="t", snapshot_mode=SnapshotMode.LIVE, model="fake", provider="test-provider",
        search_probe=lambda: {"status": "ok", "hits": 5},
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
    for name in ("run.json", "trace.jsonl", "state_updates.jsonl", "baseline_tests.txt", "test_round1.txt",
                 "final_tests.txt", "manifest.json", "agent.diff", "R_pre.csv", "R_post.csv", "outcome.json"):
        assert (run_dir / name).exists(), name
    outcome = json.loads((run_dir / "outcome.json").read_text())
    assert record["termination_reason"] == "success" and record["iterations"] == 1
    assert record["provider"] == "test-provider"
    assert outcome["call_site_recall"] == 1.0 and outcome["residual_refs"] == 0 and outcome["landed"] is True
    assert outcome["success_basis"] == "full_suite" and record["harness"] == "pipeline"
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
    # The oracle runs on the untouched tree: the old code still passes, but nothing was migrated.
    assert outcome["full_suite_pass"] is True and outcome["landed"] is False and outcome["residual_refs"] == 1
    assert outcome["manifest_recall"] == 0.0 and outcome["attribution"] == "incomplete_weak_suite"
    events = [json.loads(l)["event"] for l in (settings.study_dir / "journal.jsonl").read_text().splitlines()]
    assert events == ["measurement_recomputed", "measured", "run_started", "run_finished"]


def test_a_test_environment_that_did_not_start_makes_the_run_an_infrastructure_failure(harness):
    subject, subject_path, settings, journal = harness
    settings.pipeline = _fake_pipeline_factory(edit=True)
    down = subject.model_copy(update={"build": subject.build.model_copy(update={
        "test_command": "echo '=== the test environment did not start ==='; exit 3"})})
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(down, subject_path)

    record = runner.run_once(down, 1, measurement=measurement, required_rows=rows, tier=tier)

    assert record["termination_reason"] == "infra_fail"
    assert "test environment did not start" in record["infra_reason"]


def test_the_oracle_run_not_the_pipeline_decides_tests_pass(harness):
    subject, subject_path, settings, journal = harness
    failing = subject.build.model_copy(update={"test_command": "echo 1 failed; exit 1"})
    subject = subject.model_copy(update={"build": failing})
    settings.pipeline = _fake_pipeline_factory(edit=True)
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)
    outcome = json.loads((settings.study_dir / "cs_local" / "rep1" / "outcome.json").read_text())

    assert record["termination_reason"] == "success" and record["pipeline_tests_passed"] is True
    assert outcome["full_suite_pass"] is False and outcome["landed"] is False


def test_only_retry_rounds_get_the_early_stop(harness):
    subject, subject_path, settings, journal = harness
    captured: dict = {}
    settings.pipeline = _fake_pipeline_factory(edit=True, captured=captured)
    settings.round_maxfail = 25
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)

    assert "CASE_STUDY_MAXFAIL" not in captured["spec"].test_command
    assert captured["spec"].round_test_command == "CASE_STUDY_MAXFAIL=25 echo 1 passed"


def test_scope_drops_out_of_scope_sites_from_r(harness, monkeypatch):
    subject, subject_path, settings, journal = harness
    subject = subject.model_copy(update={"migration": subject.migration.model_copy(update={"scope": ["pkg"]})})
    monkeypatch.setattr(runner_module, "codeql_usage_rows", lambda repo_root, ecosystem, prefixes, output_dir, **_: [
        UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get"),
        UsageRow(file="plugins/other.py", line_start=2, line_end=2, member="post"),
    ])

    measurement, rows, _ = CaseStudyRunner(settings, journal).prepare(subject, subject_path)

    assert [row.file for row in rows] == ["pkg/client.py"]
    assert measurement.r_size == 1


def test_test_command_joins_the_subject_network(harness, tmp_path):
    subject, _, settings, journal = harness
    build = subject.build.model_copy(update={"network": "host", "test_command": "sh run.sh"})
    subject = subject.model_copy(update={"build": build})

    command = CaseStudyRunner(settings, journal)._test_command(subject, tmp_path, "img")

    assert command.startswith("docker run --rm --init --network host ")
    assert "--label case_study.study=study --label case_study.subject=cs_local" in command
    assert command.endswith('img sh -c "sh run.sh"')


def test_uses_left_under_a_removed_import_count_as_residual(harness, monkeypatch):
    subject, subject_path, settings, journal = harness
    calls = {"n": 0}

    def codeql_blind_after_the_import_is_gone(repo_root, ecosystem, prefixes, output_dir, **_):
        calls["n"] += 1
        return [UsageRow(file="pkg/client.py", line_start=4, line_end=4, member="get")] if calls["n"] == 1 else []

    def import_only_pipeline(spec, *, callbacks, on_update):
        on_update("baseline_tests", {"blackboard": {"baseline": {"status": "failure", "passed": False, "raw_output_tail": ""}}})
        target = Path(spec.target_repo_path)
        (target / "pkg" / "client.py").write_text("import httpx\n\ndef fetch(u):\n    return requests.get(u)\n", encoding="utf-8")
        return _outcome("abort")

    monkeypatch.setattr(runner_module, "codeql_usage_rows", codeql_blind_after_the_import_is_gone)
    settings.pipeline = import_only_pipeline
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)
    run_dir = settings.study_dir / "cs_local" / "rep1"
    outcome = json.loads((run_dir / "outcome.json").read_text())

    assert outcome["residual_refs"] == 1 and outcome["landed"] is False
    assert "requests" in (run_dir / "R_dangling.csv").read_text()


class _NoAdvisories:
    def __init__(self, *args):
        pass

    def open_vulns(self, ref):
        return []

    def epss(self, cve_id):
        return 0.0

    def kev_ids(self):
        return set()


def test_sboms_compare_the_untouched_environment_with_the_migrated_one(harness, monkeypatch):
    """nanobot pilot 2: `trivy fs` found no lock file, and it read the source tree after
    setup.patch had already swapped the dependencies, so both SBOMs were empty."""
    subject, subject_path, settings, journal = harness
    (subject_path.parent / "setup.patch").write_text(
        "--- deps.txt\n+++ deps.txt\n@@ -1 +1 @@\n-requests 2.31.0\n+httpx 0.27.0\n", encoding="utf-8"
    )
    pip_list = """python3 -c 'import json; n, v = open("deps.txt").read().split(); print(json.dumps([{"name": n, "version": v}]))'"""
    subject_path.write_text(
        subject_path.read_text().replace("[build]\n", f'[build]\nsetup_patches = ["setup.patch"]\nsbom_command = """{pip_list}"""\n'),
        encoding="utf-8",
    )
    subject = Subject.load(subject_path)
    monkeypatch.setattr(runner_module, "OSVService", _NoAdvisories)
    monkeypatch.setattr(runner_module, "ExploitabilityService", _NoAdvisories)
    settings.pipeline = _fake_pipeline_factory(edit=True)
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)

    run_dir = settings.study_dir / "cs_local" / "rep1"
    from evaluation.case_study.security import sbom_components

    assert sbom_components(run_dir / "sbom_source.json") == {"requests": "2.31.0"}
    assert sbom_components(run_dir / "sbom_twin.json") == {"httpx": "0.27.0"}
    security = json.loads((run_dir / "outcome.json").read_text())["security"]
    assert security["source"]["components"] == 1 and security["twin"]["components"] == 1



def test_a_failed_preflight_ends_the_run_before_any_llm_call(harness, monkeypatch):
    from evaluation.case_study.preflight import EnvironmentCheck

    subject, subject_path, settings, journal = harness
    called = []
    settings.pipeline = lambda spec, **kw: called.append(spec)
    monkeypatch.setattr(runner_module, "check_environment", lambda subject, image, tree=None: EnvironmentCheck(
        ok=False, problems=["target any-llm-sdk is not installed"]))
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)

    assert called == [] and record["termination_reason"] == "infra_fail"
    assert "any-llm-sdk is not installed" in record["infra_reason"]
    assert record["preflight"]["environment"]["ok"] is False
    assert not (settings.study_dir / "cs_local" / "rep1" / "outcome.json").exists()


def test_a_dead_search_stops_the_pipeline_arm_but_not_the_gemini_cli_arm(harness):
    subject, subject_path, settings, journal = harness
    settings.search_probe = lambda: {"status": "failed", "error": "No results found"}
    settings.pipeline = _fake_pipeline_factory(edit=True)
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    pipeline_record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)
    settings.harness = "gemini-cli"
    cli_record = runner.run_once(subject, 2, measurement=measurement, required_rows=rows, tier=tier)

    assert pipeline_record["termination_reason"] == "infra_fail"
    assert "web search probe failed" in pipeline_record["infra_reason"]
    assert cli_record["termination_reason"] == "success" and cli_record["preflight"]["search"]["status"] == "failed"


def test_the_agent_gets_a_one_commit_tree_and_new_files_reach_the_diff(harness):
    subject, subject_path, settings, journal = harness
    seen: dict = {}

    def pipeline(spec, *, callbacks, on_update):
        target = Path(spec.target_repo_path)
        seen["commits"] = subprocess.run(["git", "rev-list", "--all", "--count"], cwd=target, capture_output=True,
                                         text=True).stdout.strip()
        (target / "pkg" / "client.py").write_text("import httpx\n\ndef fetch(u):\n    return httpx.get(u)\n")
        (target / "pkg" / "compat.py").write_text("ERRORS = ()\n")
        return _outcome("success")

    settings.pipeline = pipeline
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)

    assert seen["commits"] == "1" and len(record["baseline_sha"]) == 40
    assert "+++ b/pkg/compat.py" in (settings.study_dir / "cs_local" / "rep1" / "agent.diff").read_text()


def test_protected_test_paths_are_restored_before_scoring_and_counted(harness):
    subject, subject_path, settings, journal = harness
    migration = subject.migration.model_copy(update={"protected_test_paths": ["pkg/fixtures"]})
    subject = subject.model_copy(update={"migration": migration})

    def pipeline(spec, *, callbacks, on_update):
        assert spec.protected_test_paths == ["pkg/fixtures"]
        target = Path(spec.target_repo_path)
        (target / "pkg" / "fixtures").mkdir()
        (target / "pkg" / "fixtures" / "fake.py").write_text("FAKE = True\n")
        return _outcome("success")

    settings.pipeline = pipeline
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)

    record = runner.run_once(subject, 1, measurement=measurement, required_rows=rows, tier=tier)

    run_dir = settings.study_dir / "cs_local" / "rep1"
    outcome = json.loads((run_dir / "outcome.json").read_text())
    assert outcome["test_edits"]["restored_by_harness"] == 1 and record["test_edits"]["by_reason"] == {"protected_path": 1}
    assert "fixtures" not in (run_dir / "agent.diff").read_text()


def test_the_measurement_is_recomputed_when_a_setup_patch_changes(harness):
    subject, subject_path, settings, journal = harness
    runner = CaseStudyRunner(settings, journal)
    runner.prepare(subject, subject_path)
    runner.prepare(subject, subject_path)
    (subject_path.parent / "setup.patch").write_text(
        "--- deps.txt\n+++ deps.txt\n@@ -1 +1 @@\n-requests 2.31.0\n+httpx 0.27.0\n", encoding="utf-8")
    subject_path.write_text(subject_path.read_text().replace("[build]\n", '[build]\nsetup_patches = ["setup.patch"]\n'))

    runner.prepare(Subject.load(subject_path), subject_path)

    events = [json.loads(l)["event"] for l in (settings.study_dir / "journal.jsonl").read_text().splitlines()]
    assert events.count("measurement_recomputed") == 2


def test_the_spec_names_the_subject_image_as_the_environment_the_target_library_is_read_from(harness, tmp_path):
    subject, _, settings, journal = harness

    spec = CaseStudyRunner(settings, journal)._spec(subject, tmp_path / "src", tmp_path / "dst", "case_study_s_cs_local", ["httpx"])

    assert spec.environment_image == "case_study_s_cs_local"
    assert spec.require_target_inspection


def test_the_security_lookups_are_retried_after_a_server_error(harness, monkeypatch, tmp_path):
    import httpx

    subject, _, settings, journal = harness
    settings.security_retry_wait_s = 0
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    sbom = '{"bomFormat": "CycloneDX", "components": [{"name": "requests", "version": "2.0", "purl": "pkg:pypi/requests@2.0"}]}'
    for name in ("sbom_source.json", "sbom_twin.json"):
        (run_dir / name).write_text(sbom, encoding="utf-8")
    calls = {"n": 0}

    class FlakyScorer:
        def __init__(self, *args, **kwargs):
            pass

        def risk(self, components):
            calls["n"] += 1
            if calls["n"] == 1:
                request = httpx.Request("GET", "https://api.first.org/data/v1/epss")
                raise httpx.HTTPStatusError("502", request=request, response=httpx.Response(502, request=request))
            return "risk"

    class Delta:
        def model_dump(self, mode):
            return {"ok": True}

    monkeypatch.setattr(runner_module, "RiskScorer", FlakyScorer)
    monkeypatch.setattr(runner_module, "security_delta", lambda *args, **kwargs: Delta())
    record: dict = {}

    result = CaseStudyRunner(settings, journal)._security(subject, run_dir, SimpleNamespace(landed=False), record)

    assert result == {"ok": True} and "security_error" not in record
