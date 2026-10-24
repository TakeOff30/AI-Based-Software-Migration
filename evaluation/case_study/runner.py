"""Execute one subject, one repetition at a time, and save everything.

A run never overwrites another. Every artifact a reader may need to explain the
outcome is written even when the pipeline crashes: the trace, every state update,
the diff, the manifest, both CodeQL passes, the SBOMs and the scores.

    build the agent's tree (one commit) and the study's image
    preflight: target imports, source gone, web search      -> infra_fail, no LLM call, when it fails
    the pipeline or the Gemini CLI migrates the tree
    restore protected test paths and pytest configuration    (both arms)
    the project's suite, then the oracle, each in a fresh container, junit XML
    score: oracle, regressions against the reference run, residual uses, recall

"Tests pass" is decided by the harness, not by the pipeline. The pipeline's own
retry rounds may run a shortened suite (`round_maxfail`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from candidate_retrieval.services.exploitability import ExploitabilityService
from candidate_retrieval.services.osv import OSVService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from models import MigrationSpec, PipelineOutcome
from models.testing import TestEditRecord
from tools import execution, knowledge
from tools.search_backend import LiveDDGSBackend, RecordedSearchBackend, set_search_backend

from .analysis import INFRA_REASONS  # noqa: F401  (re-exported: the reasons that are rerun)
from .measure import (
    codeql_usage_rows,
    dangling_uses,
    ecosystem_object,
    mark_direct,
    measure_subject,
    read_rows_csv,
    target_library_patches,
    write_rows_csv,
)
from .oracle import (
    ORACLE_JUNIT,
    SUITE_JUNIT,
    OracleScore,
    ReferenceTests,
    TestOutcomes,
    expected_node_ids,
    files_referencing,
    read_junit,
    regressions,
    score_oracle,
    stage_support,
    test_files,
)
from .preflight import EnvironmentCheck, check_environment, probe_search
from .scoring import RunScores, UsageRow, score_run, test_edit_summary
from .security import RiskScorer, generate_sbom, sbom_components, security_delta, write_maven_sbom, write_pip_sbom
from .source_reach import source_touching_tests
from .study import Journal
from .subject import Subject, SubjectMeasurement, Tier, TierThresholds, assign_tier
from .trace import TraceCallbackHandler, TraceRecorder
from .workspace import SubjectWorkspace, agent_diff, restore_harness_files

TERMINATION_REASONS = (
    "success",
    "pipeline_abort",
    "max_retries",
    "llm_budget",
    "no_progress",
    "cli_timeout",
    "recursion_limit",
    "test_timeout",
    "llm_timeout",
    "llm_unavailable",
    "harness_error",
    "infra_fail",
)
#: Marker `tools.execution.run_tests` writes when the test command hit its timeout.
_TEST_TIMEOUT_MARKER = "test run timed out after"
#: Must match oracle_support/run_tests.sh: run_suite.sh could not start the tests (a test service did not come up).
_ENVIRONMENT_DOWN_MARKER = "=== the test environment did not start ==="
#: Environment variable the subject images read to stop a retry round after N failures.
ROUND_MAXFAIL_ENV = "CASE_STUDY_MAXFAIL"
SECURITY_ATTEMPTS = 3
#: Where run_suite.sh / run_oracle.sh write suite.xml / oracle.xml when set.
JUNIT_DIR_ENV = "CASE_STUDY_JUNIT_DIR"
#: run_tests.sh runs the suite alone; the harness runs the oracle in a container of its own.
SKIP_ORACLE_ENV = "CASE_STUDY_SKIP_ORACLE"
_CONTAINER_JUNIT_DIR = "/case_study_junit"
_ORACLE_COMMAND = "sh /opt/case_study/run_oracle.sh"
_SUITE_ONLY_COMMAND = "sh /opt/case_study/install.sh && . /opt/case_study/offline_env.sh && sh /opt/case_study/run_suite.sh"

_CURRENT_UID_GID = f"{os.getuid()}:{os.getgid()}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value


def _docker_name(text: str) -> str:
    return re.sub(r"[^a-z0-9_.-]+", "-", text.lower())


# --- classification ---------------------------------------------------------------


def _provider_failure(error: BaseException) -> bool:
    """The model provider refused or failed the call (quota, overload, network): rerun the run."""
    from utils.agent_middleware import is_retryable_model_error

    return isinstance(error, Exception) and (is_retryable_model_error(error) or type(error).__name__ == "ResponseError")


def _environment_down(run_dir: Path, baseline_output: str) -> str | None:
    """Where the test environment failed to start during the run, if it did: that round's feedback was not a test result."""
    if _ENVIRONMENT_DOWN_MARKER in baseline_output:
        return "the test environment did not start in the baseline test run"
    for path in sorted(run_dir.glob("test_round*.txt")):
        if _ENVIRONMENT_DOWN_MARKER in path.read_text(encoding="utf-8", errors="replace"):
            return f"the test environment did not start in {path.stem}"
    return None


def termination_reason(outcome: PipelineOutcome | None, error: BaseException | None, *, test_timed_out: bool) -> str:
    """One fixed label per run for why it stopped; decides the 'stopped early' codebook entries."""
    if error is not None:
        name = type(error).__name__
        text = str(error).lower()
        if "GraphRecursionError" in name or "recursion limit" in text:
            return "recursion_limit"
        if "timeout" in name.lower() or "timed out" in text:
            return "llm_timeout"
        if _provider_failure(error):
            return "llm_unavailable"
        if name == "TargetInspectionError":
            return "infra_fail"
        return "harness_error"
    if test_timed_out:
        return "test_timeout"
    if outcome is None or outcome.outcome is None:
        return "harness_error"
    result = outcome.outcome
    if result.status == "success":
        return "success"
    if result.stop_reason in ("no_progress", "cli_timeout"):
        return result.stop_reason
    if result.budget_exceeded == "fixer_iterations":
        return "max_retries"
    if result.budget_exceeded == "llm_calls":
        return "llm_budget"
    if "recursion limit" in (result.abort_reason or "").lower():
        return "recursion_limit"
    return "pipeline_abort"


def preflight_failure(environment: EnvironmentCheck, search: dict[str, Any], harness: str) -> str | None:
    """Why the run must not start, or None. The Gemini CLI does not use the pipeline's search backend."""
    if not environment.ok:
        return "environment: " + "; ".join(environment.problems)
    if harness == "pipeline" and search.get("status") == "failed":
        return f"web search probe failed: {search.get('error') or 'no results'}"
    return None


# --- per-run artifact writer -----------------------------------------------------------


class StateUpdateWriter:
    """Persists every LangGraph update; keeps the baseline test result for the scorer."""

    def __init__(self, run_dir: Path):
        self._path = run_dir / "state_updates.jsonl"
        self.baseline_output: str = ""
        self.baseline_timed_out = False

    def __call__(self, node: str, update: Any) -> None:
        payload = _dump(update)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now(), "node": node, "update": payload}, default=str) + "\n")
        if node != "baseline_tests" or not isinstance(payload, dict):
            return
        baseline = (payload.get("blackboard") or {}).get("baseline")
        if isinstance(baseline, dict):
            self.baseline_output = str(baseline.get("raw_output_tail") or "")
            self.baseline_timed_out = (
                baseline.get("status") == "timeout" or _TEST_TIMEOUT_MARKER in self.baseline_output.lower()
            )


def relative_manifest_rows(rows: list[dict[str, Any]], target_root: Path) -> list[dict[str, Any]]:
    root = target_root.resolve()
    out = []
    for row in rows:
        path = Path(str(row.get("file_path", "")))
        try:
            file = path.resolve().relative_to(root).as_posix()
        except ValueError:
            file = path.as_posix()
        out.append(
            {
                "file": file,
                "line_start": row.get("line_start"),
                "line_end": row.get("line_end"),
                "package": row.get("package_name"),
                "api_call": row.get("api_call"),
            }
        )
    return out


@dataclass
class FinalTests:
    """The harness's own test runs on the migrated tree."""

    suite_passed: bool
    suite_output: str
    suite: TestOutcomes | None
    oracle: OracleScore | None
    timed_out: bool
    oracle_output: str = ""


# --- the runner ---------------------------------------------------------------------------


@dataclass
class RunnerSettings:
    study_dir: Path
    #: Parent of every study's workspace; the runner works in `<workspace_dir>/<study id>/`.
    workspace_dir: Path
    snapshot_dir: Path
    snapshot_id: str
    snapshot_mode: SnapshotMode = SnapshotMode.RECORD
    thresholds: TierThresholds = field(default_factory=TierThresholds)
    max_retries: int = 5
    #: Retry rounds stop after this many failures; None runs the full suite every round.
    round_maxfail: int | None = None
    model: str = field(default_factory=lambda: os.getenv("MODEL", "unknown"))
    #: Recorded per run: the same weights served by another provider are another setup.
    provider: str = "unknown"
    #: "pipeline" or "gemini-cli"; decides whether a failed search probe stops the run.
    harness: str = "pipeline"
    #: Injected so tests can run the loop without a graph; defaults to `main.run_pipeline`.
    pipeline: Callable[..., PipelineOutcome] | None = None
    #: Injected so tests run without the network; defaults to `preflight.probe_search`.
    search_probe: Callable[[], dict[str, Any]] | None = None
    #: Seconds before the n-th retry of the security lookups is n times this.
    security_retry_wait_s: float = 10.0

    @property
    def study_id(self) -> str:
        return _docker_name(self.study_dir.name)


class CaseStudyRunner:
    def __init__(self, settings: RunnerSettings, journal: Journal):
        self._s = settings
        self._journal = journal
        self._store = SnapshotStore(root=settings.snapshot_dir, snapshot_id=settings.snapshot_id, mode=settings.snapshot_mode)
        self._references: dict[str, ReferenceTests | None] = {}

    # -- preparation -----------------------------------------------------------------

    def workspace(self, subject: Subject) -> SubjectWorkspace:
        return SubjectWorkspace(self._s.workspace_dir / self._s.study_id, subject)

    def source_checkout(self, subject: Subject) -> Path:
        """The base commit plus the setup patches, rebuilt when either changes."""
        return self.workspace(subject).source()

    def untouched_checkout(self, subject: Subject) -> Path:
        """The base commit without the setup patches: the environment before the developer's change."""
        return self.workspace(subject).untouched()

    def image_tag(self, subject: Subject, suffix: str = "") -> str:
        return _docker_name(f"case_study_{self._s.study_id}_{subject.id}{suffix}")

    def prepare(self, subject: Subject, subject_path: Path) -> tuple[SubjectMeasurement, list[UsageRow], Tier]:
        """Measure R and the size on the untouched tree, and the reference test run; cached by input hash.

        Writes <id>.measured.json, <id>.R_pre.csv and <id>.reference_tests.json next to the subject file,
        and the subject's SBOMs when they are missing.
        """
        self._write_missing_sboms(subject)
        source = self.source_checkout(subject)
        rows_path = subject_path.with_suffix(".R_pre.csv")
        measured_path = subject_path.with_suffix(".measured.json")
        key = subject.measurement_key()
        cached = measured_path.exists() and rows_path.exists() and SubjectMeasurement.read(measured_path).inputs_sha256 == key
        if cached:
            measurement = SubjectMeasurement.read(measured_path)
            rows = read_rows_csv(rows_path)
        else:
            rows = self._outgoing_uses(subject, source, "pre")
            write_rows_csv(rows, rows_path)
            measurement = measure_subject(subject, source, rows)
            measurement.write(measured_path)
            self._journal.log("measurement_recomputed", subject=subject.id, inputs_sha256=key)
        self._references[subject.id] = self._reference_tests(subject, subject_path)
        tier = assign_tier(measurement, self._s.thresholds)
        self._journal.log("measured", subject=subject.id, tier=tier, **measurement.model_dump(exclude={"subject_id"}))
        return measurement, rows, tier

    def _write_missing_sboms(self, subject: Subject) -> None:
        """`sbom_command` on the untouched tree gives `sbom_source`, on the tree after the setup patches `sbom_target`."""
        wanted = ((self.untouched_checkout, subject.migration.sbom_source), (self.source_checkout, subject.migration.sbom_target))
        missing = [(checkout(subject), path) for checkout, path in wanted if not path.exists()]
        if not missing:
            return
        if not subject.build.sbom_command:
            raise ValueError(f"{subject.id}: SBOM files are missing and the subject has no sbom_command to write them")
        image = self._build_image(subject, self.untouched_checkout(subject).parent, self.image_tag(subject, "_reference"))
        write_sbom = write_maven_sbom if subject.ecosystem == "maven" else write_pip_sbom
        for tree, path in missing:
            listed = subprocess.run(
                self._test_command(subject, tree, image, command=subject.build.sbom_command),
                shell=True, cwd=tree, check=True, capture_output=True, text=True, timeout=subject.build.test_timeout_s,
            )
            write_sbom(listed.stdout, path)
        self._journal.log("sboms_written", subject=subject.id, files=[path.name for _, path in missing])

    def _outgoing_uses(self, subject: Subject, tree: Path, label: str) -> list[UsageRow]:
        """CodeQL uses of the outgoing library in `tree`, restricted to the subject's scope, marked direct or not."""
        rows = codeql_usage_rows(tree, subject.ecosystem, subject.migration.outgoing, self.workspace(subject).codeql_dir(label),
                                 removed_libraries=subject.sbom_diff().removed)
        in_scope = [row for row in rows if subject.migration.in_scope(row.file)]
        return mark_direct(in_scope, tree, subject.migration.outgoing) if subject.ecosystem == "pypi" else in_scope

    def _reference_tests(self, subject: Subject, subject_path: Path) -> ReferenceTests | None:
        """The suite on the untouched environment (source library installed), by node id. Needs an oracle subject."""
        path = subject_path.with_suffix(".reference_tests.json")
        key = subject.reference_key()
        if path.exists():
            reference = ReferenceTests.read(path)
            if reference.inputs_sha256 == key:
                return reference
        if subject.build.dockerfile is None or subject.build.oracle_dir is None:
            return None
        workspace = self.workspace(subject)
        tree = workspace.root / "reference" / subject.checkout_name
        shutil.rmtree(tree.parent, ignore_errors=True)
        shutil.copytree(self.untouched_checkout(subject), tree, symlinks=True)
        junit = workspace.root / "reference" / "junit"
        junit.mkdir(parents=True)
        image = self._build_image(subject, self.untouched_checkout(subject).parent, self.image_tag(subject, "_reference"))
        try:
            result = execution.run_tests(
                self._test_command(subject, tree, image, env={JUNIT_DIR_ENV: _CONTAINER_JUNIT_DIR},
                                   mounts={junit: _CONTAINER_JUNIT_DIR}, command=_SUITE_ONLY_COMMAND),
                str(tree), timeout_seconds=subject.build.test_timeout_s, truncate_tail_lines=None,
            )
        finally:
            subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
        output = str(result.get("raw_output") or result.get("message") or "")
        (workspace.root / "reference" / "reference_tests.txt").write_text(output, encoding="utf-8")
        test_root = tree / subject.build.test_root
        files = test_files(test_root, subject.ecosystem)
        outcomes = read_junit(junit / SUITE_JUNIT, files)
        if outcomes is None:
            raise RuntimeError(f"the reference run of {subject.id} wrote no junit file; see {workspace.root / 'reference'}")
        passed = sorted(node for node, outcome in outcomes.outcomes.items() if outcome == "passed")
        reference = ReferenceTests(
            subject_id=subject.id,
            inputs_sha256=key,
            counts={kind: outcomes.count(kind) for kind in ("passed", "failed", "error", "skipped")}
            | {"collection_errors": len(outcomes.collection_errors)},
            source_touching_files=files_referencing(test_root, files, subject.migration.outgoing),
            source_touching_tests=source_touching_tests(test_root, passed, subject.migration.outgoing, subject.ecosystem),
            passed=passed,
        )
        reference.write(path)
        self._journal.log("reference_tests", subject=subject.id, inputs_sha256=key, **reference.counts,
                          regression_set=len(reference.regression_set()))
        return reference

    # -- one repetition --------------------------------------------------------------------

    def run_dir(self, subject: Subject, rep: int) -> Path:
        return self._s.study_dir / subject.id / f"rep{rep}"

    def _build_image(self, subject: Subject, context: Path, tag: str) -> str | None:
        dockerfile = subject.build.dockerfile
        if dockerfile is None:
            return None
        stage_support(subject, context)
        proc = subprocess.run(
            ["docker", "build", "--network=host", "-f", str(dockerfile), "-t", tag, str(context)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker build failed for {subject.id}:\n{proc.stdout}\n{proc.stderr}")
        return tag

    def _labels(self, subject: Subject) -> dict[str, str]:
        return {"case_study.study": self._s.study_id, "case_study.subject": subject.id}

    def _test_command(
        self,
        subject: Subject,
        target: Path,
        image: str | None,
        *,
        env: dict[str, str] | None = None,
        command: str | None = None,
        mounts: dict[Path, str] | None = None,
    ) -> str:
        env = env or {}
        command = subject.build.test_command if command is None else command
        if image is None:
            prefix = " ".join(f"{key}={value}" for key, value in env.items())
            return f"{prefix} {command}".strip()
        flags = "".join(f" -e {key}={value}" for key, value in env.items())
        flags += "".join(f" --label {key}={value}" for key, value in self._labels(subject).items())
        flags += "".join(f" -v {path.resolve()}:{inside}" for path, inside in (mounts or {}).items())
        # --init: a timeout's SIGTERM reaches the tests through tini, so the container stops and --rm removes it.
        docker = (
            f"docker run --rm --init --network {subject.build.network} --user {_CURRENT_UID_GID}{flags}"
            f" -v {target.resolve()}:{subject.build.workdir} {image}"
        )
        if command:
            docker += f" sh -c {json.dumps(command)}"
        return docker

    def _round_env(self) -> dict[str, str]:
        return {ROUND_MAXFAIL_ENV: str(self._s.round_maxfail)} if self._s.round_maxfail else {}

    def _spec(self, subject: Subject, source: Path, target: Path, image: str | None, target_roots: list[str]) -> MigrationSpec:
        return MigrationSpec(
            migration_type=subject.migration.migration_type,
            ecosystem=subject.ecosystem,
            sbom_diff=subject.sbom_diff(),
            source_repo_path=source,
            target_repo_path=target,
            test_command=self._test_command(subject, target, image),
            round_test_command=self._test_command(subject, target, image, env=self._round_env()),
            test_timeout_s=subject.build.test_timeout_s,
            python_version=subject.build.python_version,
            max_retries=self._s.max_retries,
            scan_prefixes=list(subject.migration.outgoing),
            scan_paths=list(subject.migration.scope) or None,
            source_libraries=list(subject.migration.source_libraries),
            target_libraries=list(subject.migration.target_libraries),
            target_import_roots=target_roots,
            protected_test_paths=list(subject.migration.protected_test_paths),
            test_edit_policy=subject.migration.test_edit_policy,
            environment_image=image,
            require_target_inspection=True,
        )

    def _freeze_lookups(self, subject: Subject) -> None:
        """Route the migrator's web and changelog reads through the snapshot store."""
        knowledge.configure(ecosystem=subject.ecosystem, cache=self._store)
        set_search_backend(RecordedSearchBackend(LiveDDGSBackend(), self._store))

    def _probe_search(self) -> dict[str, Any]:
        return self._s.search_probe() if self._s.search_probe else probe_search(self._s.snapshot_mode)

    def run_once(
        self,
        subject: Subject,
        rep: int,
        *,
        measurement: SubjectMeasurement,
        required_rows: list[UsageRow],
        tier: Tier,
    ) -> dict[str, Any]:
        run_dir = self.run_dir(subject, rep)
        if run_dir.exists():
            raise FileExistsError(f"{run_dir} exists; a run is never overwritten. Use --rerun with a reason.")
        run_dir.mkdir(parents=True)
        run_id = f"{subject.id}-rep{rep}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        write_rows_csv(required_rows, run_dir / "R_pre.csv")
        record: dict[str, Any] = {
            "run_id": run_id,
            "study_id": self._s.study_id,
            "harness": self._s.harness,
            "subject": subject.id,
            "rep": rep,
            "tier": tier,
            "migration_kind": subject.migration.migration_kind,
            "ecosystem": subject.ecosystem,
            "model": self._s.model,
            "provider": self._s.provider,
            "snapshot_id": self._s.snapshot_id,
            "snapshot_mode": self._s.snapshot_mode.value,
            "started_at": _now(),
            **measurement.model_dump(exclude={"subject_id", "measured_at"}),
        }
        self._journal.log("run_started", run_id=run_id, subject=subject.id, rep=rep)
        started = time.monotonic()
        outcome: PipelineOutcome | None = None
        error: BaseException | None = None
        image: str | None = None
        refused: str | None = None
        updates = StateUpdateWriter(run_dir)
        recorder = TraceRecorder(run_dir, run_id=run_id)
        workspace = self.workspace(subject)
        source = workspace.source()
        target: Path | None = None
        baseline_sha = ""
        target_roots: list[str] = []
        try:
            target, baseline_sha = workspace.fresh_target(rep)
            record["baseline_sha"] = baseline_sha
            image = self._build_image(subject, target.parent, self.image_tag(subject))
            environment = check_environment(subject, image, target)
            target_roots = environment.import_roots
            search = self._probe_search()
            record["preflight"] = {"environment": environment.model_dump(), "search": search}
            refused = preflight_failure(environment, search, self._s.harness)
            if refused is None:
                self._freeze_lookups(subject)
                spec = self._spec(subject, source, target, image, target_roots)
                pipeline = self._s.pipeline or self._default_pipeline()
                outcome = pipeline(spec, callbacks=[TraceCallbackHandler(recorder)], on_update=updates)
            else:
                self._journal.log("preflight_failed", run_id=run_id, reason=refused)
        except BaseException as exc:  # every failure is data; the artifacts must still be written
            error = exc
            (run_dir / "error.txt").write_text("".join(traceback.format_exception(exc)), encoding="utf-8")
        finally:
            record["wall_time_s"] = round(time.monotonic() - started, 1)
            record["finished_at"] = _now()

        rounds = [r for r in recorder.records() if r.get("kind") == "test_round"]
        round_timed_out = bool(rounds) and _TEST_TIMEOUT_MARKER in str(rounds[-1].get("output_tail") or "").lower()
        reason = termination_reason(outcome, error, test_timed_out=round_timed_out)
        infra_reason = refused or ("baseline test run timed out" if updates.baseline_timed_out else None)
        infra_reason = infra_reason or _environment_down(run_dir, updates.baseline_output)
        result = outcome.outcome if outcome else None
        record["error"] = None if error is None else f"{type(error).__name__}: {error}"
        record["iterations"] = result.fixer_iterations if result else 0
        record["test_rounds"] = len(rounds)
        record["outcome"] = result.status if result else None
        record["abort_reason"] = result.abort_reason if result else None
        record["budget_exceeded"] = result.budget_exceeded if result else None
        record["pipeline_tests_passed"] = result.tests_passed if result else None
        record["llm_calls"] = result.llm_calls if result else None
        if outcome is not None and outcome.harness_metadata:
            record["harness_metadata"] = outcome.harness_metadata

        self._write_baseline_output(run_dir, updates)
        if target is not None and refused is None:
            restored = restore_harness_files(target, baseline_sha, list(subject.migration.protected_test_paths))
            test_edits = list(outcome.test_edits) if outcome else []
            record["test_edits"] = test_edit_summary(test_edits, restored)
            final = self._final_tests(subject, target, image, run_dir, record)
            if final.timed_out:
                infra_reason = infra_reason or "the harness's final test run timed out"
            if _ENVIRONMENT_DOWN_MARKER in final.suite_output + final.oracle_output:
                infra_reason = infra_reason or "the test environment did not start in the harness's final test run"
            scores = self._write_post_run_artifacts(
                subject, source, target, baseline_sha, image, run_dir, updates, required_rows, record, outcome, final,
                test_edits, restored, target_roots,
            )
            record.update({key: getattr(scores, key) for key in ("success", "landed", "oracle_passed", "oracle_total",
                                                                  "full_suite_pass", "outgoing_removed",
                                                                  "target_library_patched")})
            record["regressions"] = None if scores.regressions is None else len(scores.regressions)
        if infra_reason:
            reason, record["infra_reason"] = "infra_fail", infra_reason
        record["termination_reason"] = reason
        (run_dir / "run.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
        self._journal.log("run_finished", run_id=run_id, termination_reason=reason, wall_time_s=record["wall_time_s"])
        self._remove_containers(subject)
        if image:
            subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
        return record

    def _remove_containers(self, subject: Subject) -> None:
        """Containers a killed test run left behind, by this study's and subject's labels."""
        filters = [arg for key, value in self._labels(subject).items() for arg in ("--filter", f"label={key}={value}")]
        try:
            listed = subprocess.run(["docker", "ps", "-aq", *filters], capture_output=True, text=True).stdout.split()
        except OSError:
            return
        if listed:
            subprocess.run(["docker", "rm", "-f", *listed], capture_output=True)

    def _final_tests(
        self, subject: Subject, target: Path, image: str | None, run_dir: Path, record: dict[str, Any]
    ) -> FinalTests:
        """The suite, then the oracle, each in a fresh container on the migrated tree."""
        junit = run_dir / "junit"
        junit.mkdir(exist_ok=True)
        inside = _CONTAINER_JUNIT_DIR if image else str(junit.resolve())
        env = {JUNIT_DIR_ENV: inside}
        mounts = {junit: _CONTAINER_JUNIT_DIR} if image else None

        started = time.monotonic()
        suite_run = execution.run_tests(
            self._test_command(subject, target, image, env={**env, SKIP_ORACLE_ENV: "1"}, mounts=mounts),
            str(target), timeout_seconds=subject.build.test_timeout_s, truncate_tail_lines=None,
        )
        suite_output = str(suite_run.get("raw_output") or suite_run.get("message") or "")
        (run_dir / "final_tests.txt").write_text(suite_output, encoding="utf-8")
        record["final_tests_wall_time_s"] = round(time.monotonic() - started, 1)
        timed_out = record["final_tests_timed_out"] = _TEST_TIMEOUT_MARKER in suite_output.lower()
        suite = read_junit(junit / SUITE_JUNIT, test_files(target / subject.build.test_root, subject.ecosystem))

        oracle: OracleScore | None = None
        oracle_output = ""
        if subject.build.oracle_dir is not None:
            started = time.monotonic()
            oracle_run = execution.run_tests(
                self._test_command(subject, target, image, env=env, mounts=mounts, command=_ORACLE_COMMAND),
                str(target), timeout_seconds=subject.build.test_timeout_s, truncate_tail_lines=None,
            )
            oracle_output = str(oracle_run.get("raw_output") or oracle_run.get("message") or "")
            (run_dir / "oracle_tests.txt").write_text(oracle_output, encoding="utf-8")
            record["oracle_wall_time_s"] = round(time.monotonic() - started, 1)
            record["oracle_timed_out"] = _TEST_TIMEOUT_MARKER in oracle_output.lower()
            timed_out = timed_out or record["oracle_timed_out"]
            expected = expected_node_ids(subject)
            oracle = score_oracle(read_junit(junit / ORACLE_JUNIT, {node.split("::", 1)[0] for node in expected}), expected)
        if timed_out:
            self._journal.log("oracle_timeout", run_id=record["run_id"])
        return FinalTests(bool(suite_run.get("passed")), suite_output, suite, oracle, timed_out, oracle_output)

    @staticmethod
    def _default_pipeline() -> Callable[..., PipelineOutcome]:
        from main import run_pipeline  # graph modules build LLM clients at import time

        return run_pipeline

    @staticmethod
    def _write_baseline_output(run_dir: Path, updates: StateUpdateWriter) -> None:
        """The trace handler writes one `test_round<k>.txt` per round as it happens."""
        (run_dir / "baseline_tests.txt").write_text(updates.baseline_output, encoding="utf-8")

    def _write_post_run_artifacts(
        self,
        subject: Subject,
        source: Path,
        target: Path,
        baseline_sha: str,
        image: str | None,
        run_dir: Path,
        updates: StateUpdateWriter,
        required_rows: list[UsageRow],
        record: dict[str, Any],
        outcome: PipelineOutcome | None,
        final: FinalTests,
        test_edits: list[TestEditRecord],
        restored: list[TestEditRecord],
        target_roots: list[str],
    ) -> RunScores:
        manifest = outcome.occurrence_manifest if outcome else None
        manifest_rows = relative_manifest_rows(
            [o.model_dump(mode="json") for o in manifest.occurrences] if manifest else [], target
        )
        (run_dir / "manifest.json").write_text(
            json.dumps({"search_summary": manifest.search_summary if manifest else None, "occurrences": manifest_rows}, indent=2),
            encoding="utf-8",
        )
        diff_text = agent_diff(target, baseline_sha)
        (run_dir / "agent.diff").write_text(diff_text, encoding="utf-8")

        residual_rows: list[UsageRow] = []
        try:
            residual_rows = self._outgoing_uses(subject, target, "post")
            write_rows_csv(residual_rows, run_dir / "R_post.csv")
        except Exception as exc:
            record["r_post_error"] = f"{type(exc).__name__}: {exc}"
            self._journal.log("r_post_failed", run_id=record["run_id"], error=record["r_post_error"])
        if subject.ecosystem == "pypi":
            # CodeQL sees a use only through its import; uses left under a removed import are found here.
            dangling = dangling_uses(source, target, {row.file for row in required_rows}, subject.migration.outgoing)
            write_rows_csv(dangling, run_dir / "R_dangling.csv")
            residual_rows = residual_rows + dangling

        reference = self._references.get(subject.id)
        twin_versions = self._sboms(subject, target, image, run_dir, record)
        scores = score_run(
            ecosystem=subject.ecosystem,
            migration_type=subject.migration.migration_type,
            required_rows=required_rows,
            residual_rows=residual_rows,
            manifest_rows=manifest_rows,
            diff_text=diff_text,
            full_suite_pass=final.suite_passed,
            baseline_output=updates.baseline_output,
            final_output=final.suite_output,
            twin_versions=twin_versions,
            upgraded={name: (c.from_version, c.to_version) for name, c in subject.sbom_diff().upgraded.items()},
            reference_tests=subject.build.reference_tests,
            oracle=final.oracle,
            regressions=regressions(reference, final.suite),
            regression_set_size=None if reference is None else len(reference.regression_set()),
            test_edits=test_edits,
            restored=restored,
            harness=self._s.harness,
            target_library_patches=target_library_patches(
                source, target, subject.migration.scope, target_roots, ecosystem=subject.ecosystem),
        )
        outcome_payload = scores.model_dump(mode="json")
        outcome_payload["security"] = self._security(subject, run_dir, scores, record)
        (run_dir / "outcome.json").write_text(json.dumps(outcome_payload, indent=2, default=str), encoding="utf-8")
        return scores

    def _sboms(
        self, subject: Subject, target: Path, image: str | None, run_dir: Path, record: dict[str, Any]
    ) -> dict[str, str] | None:
        """SBOMs of the environment before the developer's change and of the migrated tree.

        None for the twin when neither `sbom_command` nor Trivy is available, or either fails.
        """
        source = self.untouched_checkout(subject)
        try:
            if subject.build.sbom_command:
                for tree, name in ((source, "sbom_source.json"), (target, "sbom_twin.json")):
                    listed = subprocess.run(
                        self._test_command(subject, tree, image, command=subject.build.sbom_command),
                        shell=True, cwd=tree, check=True, capture_output=True, text=True,
                        timeout=subject.build.test_timeout_s,
                    )
                    write_sbom = write_maven_sbom if subject.ecosystem == "maven" else write_pip_sbom
                    write_sbom(listed.stdout, run_dir / name)
            elif not generate_sbom(source, run_dir / "sbom_source.json"):
                record["sbom_note"] = "trivy not installed; SBOM columns skipped"
                return None
            else:
                generate_sbom(target, run_dir / "sbom_twin.json")
            return sbom_components(run_dir / "sbom_twin.json")
        except Exception as exc:
            record["sbom_error"] = f"{type(exc).__name__}: {exc}"
            return None

    def _security(self, subject: Subject, run_dir: Path, scores: RunScores, record: dict[str, Any]) -> dict[str, Any] | None:
        source_path, twin_path = run_dir / "sbom_source.json", run_dir / "sbom_twin.json"
        if not (source_path.exists() and twin_path.exists()):
            return None
        # OSV and EPSS answer 5xx now and then; the store keeps every answer already read, so a retry repeats only the failed one.
        for attempt in range(1, SECURITY_ATTEMPTS + 1):
            try:
                ecosystem = ecosystem_object(subject.ecosystem)
                scorer = RiskScorer(ecosystem, osv=OSVService(ecosystem, self._store), exploitability=ExploitabilityService(self._store))
                delta = security_delta(
                    scorer.risk(sbom_components(source_path)),
                    scorer.risk(sbom_components(twin_path)),
                    landed=scores.landed,
                    target_cve=subject.migration.target_cve,
                )
                return delta.model_dump(mode="json")
            except Exception as exc:
                transient = isinstance(exc, httpx.TransportError) or (
                    isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500)
                if transient and attempt < SECURITY_ATTEMPTS:
                    time.sleep(self._s.security_retry_wait_s * attempt)
                    continue
                record["security_error"] = f"{type(exc).__name__}: {exc}"
                return None
        return None
