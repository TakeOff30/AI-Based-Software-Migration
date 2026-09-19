"""Execute one subject, one repetition at a time, and save everything.

A run never overwrites another. Every artifact a reader may need to explain the
outcome is written even when the pipeline crashes: the trace, every state update,
the diff, the manifest, both CodeQL passes, the SBOMs and the scores.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from candidate_retrieval.services.exploitability import ExploitabilityService
from candidate_retrieval.services.osv import OSVService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from models import MigrationSpec, PipelineOutcome
from tools import knowledge
from tools.search_backend import LiveDDGSBackend, RecordedSearchBackend, set_search_backend

from .measure import codeql_usage_rows, ecosystem_object, measure_subject, read_rows_csv, write_rows_csv
from .scoring import RunScores, UsageRow, score_run
from .security import RiskScorer, generate_sbom, sbom_components, security_delta
from .study import Journal
from .subject import Subject, SubjectMeasurement, Tier, TierThresholds, assign_tier
from .trace import TraceCallbackHandler, TraceRecorder

TERMINATION_REASONS = (
    "success",
    "validator_abort",
    "max_retries",
    "recursion_limit",
    "test_timeout",
    "llm_timeout",
    "harness_error",
    "infra_fail",
)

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


def _git(args: list[str], cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


# --- classification ---------------------------------------------------------------


def termination_reason(outcome: PipelineOutcome | None, error: BaseException | None, *, test_timed_out: bool) -> str:
    """One fixed label per run for why it stopped; decides the 'stopped early' codebook entries."""
    if error is not None:
        name = type(error).__name__
        text = str(error).lower()
        if "GraphRecursionError" in name or "recursion limit" in text:
            return "recursion_limit"
        if "timeout" in name.lower() or "timed out" in text:
            return "llm_timeout"
        return "harness_error"
    if test_timed_out:
        return "test_timeout"
    if outcome is None or outcome.validation_report is None:
        return "harness_error"
    report = outcome.validation_report
    if report.next_action == "success":
        return "success"
    if report.abort_reason and "maximum validation iterations" in report.abort_reason.lower():
        return "max_retries"
    return "validator_abort"


# --- per-run artifact writer -----------------------------------------------------------


class StateUpdateWriter:
    """Persists every LangGraph update; keeps the pieces the scorer needs."""

    def __init__(self, run_dir: Path):
        self._path = run_dir / "state_updates.jsonl"
        self.baseline_output: str = ""
        self.baseline_timed_out = False
        self.validation_outputs: dict[int, str] = {}
        self.last_test_timed_out = False
        self.manifest_rows: list[dict[str, Any]] = []
        self.manifest_summary: str | None = None

    def __call__(self, node: str, update: Any) -> None:
        payload = _dump(update)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now(), "node": node, "update": payload}, default=str) + "\n")
        if not isinstance(payload, dict):
            return
        baseline = payload.get("baseline_test_report")
        if isinstance(baseline, dict):
            self.baseline_output = str(baseline.get("raw_output") or "")
            self.baseline_timed_out = bool(baseline.get("timed_out"))
        report = payload.get("validation_report")
        if isinstance(report, dict):
            # Reports are zero-based; the trace counts migrate_code passes from 1.
            self.validation_outputs[int(report.get("iteration") or 0) + 1] = str(report.get("raw_output") or "")
            self.last_test_timed_out = "timed out after" in str(report.get("raw_output") or "").lower()
        manifest = payload.get("occurrence_manifest")
        if isinstance(manifest, dict):
            self.manifest_summary = manifest.get("search_summary")
            self.manifest_rows = list(manifest.get("occurrences") or [])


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


# --- the runner ---------------------------------------------------------------------------


@dataclass
class RunnerSettings:
    study_dir: Path
    workspace_dir: Path
    snapshot_dir: Path
    snapshot_id: str
    snapshot_mode: SnapshotMode = SnapshotMode.RECORD
    thresholds: TierThresholds = field(default_factory=TierThresholds)
    max_retries: int = 5
    model: str = field(default_factory=lambda: os.getenv("MODEL", "unknown"))
    #: Injected so tests can run the loop without a graph; defaults to `main.run_pipeline`.
    pipeline: Callable[..., PipelineOutcome] | None = None


class CaseStudyRunner:
    def __init__(self, settings: RunnerSettings, journal: Journal):
        self._s = settings
        self._journal = journal
        self._store = SnapshotStore(root=settings.snapshot_dir, snapshot_id=settings.snapshot_id, mode=settings.snapshot_mode)

    # -- preparation -----------------------------------------------------------------

    def source_checkout(self, subject: Subject) -> Path:
        """Clone once per subject at `base_commit`, apply setup patches, keep pristine."""
        checkout = self._s.workspace_dir / subject.id / "source" / subject.checkout_name
        if checkout.exists():
            return checkout
        checkout.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--quiet", subject.repo_url, str(checkout)], check=True)
        _git(["checkout", "--quiet", subject.base_commit], checkout)
        for patch in subject.build.setup_patches:
            _git(["apply", "-p0", str(patch)], checkout)
        return checkout

    def prepare(self, subject: Subject, subject_path: Path) -> tuple[SubjectMeasurement, list[UsageRow], Tier]:
        """Measure the subject on its untouched tree; writes <id>.measured.json and <id>.R_pre.csv."""
        source = self.source_checkout(subject)
        rows_path = subject_path.with_suffix(".R_pre.csv")
        measured_path = subject_path.with_suffix(".measured.json")
        if rows_path.exists() and measured_path.exists():
            measurement = SubjectMeasurement.read(measured_path)
            rows = read_rows_csv(rows_path)
        else:
            rows = codeql_usage_rows(source, subject.ecosystem, subject.migration.outgoing, self._codeql_dir(subject, "pre"))
            write_rows_csv(rows, rows_path)
            measurement = measure_subject(subject, source, rows)
            measurement.write(measured_path)
        tier = assign_tier(measurement, self._s.thresholds)
        self._journal.log("measured", subject=subject.id, tier=tier, **measurement.model_dump(exclude={"subject_id"}))
        return measurement, rows, tier

    def _codeql_dir(self, subject: Subject, label: str) -> Path:
        path = self._s.workspace_dir / subject.id / f"codeql_{label}"
        shutil.rmtree(path, ignore_errors=True)
        return path

    # -- one repetition --------------------------------------------------------------------

    def run_dir(self, subject: Subject, rep: int) -> Path:
        return self._s.study_dir / subject.id / f"rep{rep}"

    def _fresh_target(self, subject: Subject, rep: int) -> Path:
        source = self.source_checkout(subject)
        target = self._s.workspace_dir / subject.id / f"rep{rep}" / subject.checkout_name
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, symlinks=True)
        _git(["add", "-A"], target)
        subprocess.run(
            ["git", "-c", "user.email=case-study@local", "-c", "user.name=case-study", "-c", "commit.gpgsign=false",
             "commit", "--quiet", "--allow-empty", "-m", "case-study baseline"],
            cwd=target, check=True, capture_output=True,
        )
        return target

    def _build_image(self, subject: Subject, target: Path) -> str | None:
        dockerfile = subject.build.dockerfile
        if dockerfile is None:
            return None
        tag = f"case_study_{subject.id}".lower()
        proc = subprocess.run(
            ["docker", "build", "--network=host", "-f", str(dockerfile), "-t", tag, str(target.parent)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker build failed for {subject.id}:\n{proc.stdout}\n{proc.stderr}")
        return tag

    def _test_command(self, subject: Subject, target: Path, image: str | None) -> str:
        if image is None:
            return subject.build.test_command
        command = f"docker run --rm --user {_CURRENT_UID_GID} -v {target.resolve()}:{subject.build.workdir} {image}"
        if subject.build.test_command:
            command += f" sh -c {json.dumps(subject.build.test_command)}"
        return command

    def _spec(self, subject: Subject, source: Path, target: Path, test_command: str) -> MigrationSpec:
        return MigrationSpec(
            migration_type=subject.migration.migration_type,
            ecosystem=subject.ecosystem,
            sbom_diff=subject.sbom_diff(),
            source_repo_path=source,
            target_repo_path=target,
            test_command=test_command,
            test_timeout_s=subject.build.test_timeout_s,
            python_version=subject.build.python_version,
            max_retries=self._s.max_retries,
            scan_prefixes=list(subject.migration.outgoing),
            source_library=subject.migration.source_library,
            target_library=subject.migration.target_library,
        )

    def _freeze_lookups(self, subject: Subject) -> None:
        """Route the migrator's web and changelog reads through the snapshot store."""
        knowledge.configure(ecosystem=subject.ecosystem, cache=self._store)
        set_search_backend(RecordedSearchBackend(LiveDDGSBackend(), self._store))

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
            "subject": subject.id,
            "rep": rep,
            "tier": tier,
            "migration_kind": subject.migration.migration_kind,
            "ecosystem": subject.ecosystem,
            "model": self._s.model,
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
        updates = StateUpdateWriter(run_dir)
        source = self.source_checkout(subject)
        target: Path | None = None
        try:
            target = self._fresh_target(subject, rep)
            image = self._build_image(subject, target)
            self._freeze_lookups(subject)
            spec = self._spec(subject, source, target, self._test_command(subject, target, image))
            recorder = TraceRecorder(run_dir, run_id=run_id)
            pipeline = self._s.pipeline or self._default_pipeline()
            outcome = pipeline(spec, callbacks=[TraceCallbackHandler(recorder)], on_update=updates)
        except BaseException as exc:  # every failure is data; the artifacts must still be written
            error = exc
            (run_dir / "error.txt").write_text("".join(traceback.format_exception(exc)), encoding="utf-8")
        finally:
            record["wall_time_s"] = round(time.monotonic() - started, 1)
            record["finished_at"] = _now()

        timed_out = updates.baseline_timed_out or updates.last_test_timed_out
        reason = termination_reason(outcome, error, test_timed_out=timed_out)
        if updates.baseline_timed_out or (updates.baseline_output and not updates.validation_outputs and outcome is None and error is None):
            reason = "infra_fail"
        record["termination_reason"] = reason
        record["error"] = None if error is None else f"{type(error).__name__}: {error}"
        record["iterations"] = len(updates.validation_outputs)
        record["outcome"] = outcome.validation_report.next_action if outcome and outcome.validation_report else None
        record["abort_reason"] = outcome.validation_report.abort_reason if outcome and outcome.validation_report else None

        self._write_test_outputs(run_dir, updates)
        if target is not None:
            self._write_post_run_artifacts(subject, source, target, run_dir, updates, required_rows, record, outcome)
        (run_dir / "run.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
        self._journal.log("run_finished", run_id=run_id, termination_reason=reason, wall_time_s=record["wall_time_s"])
        if image:
            subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
        return record

    @staticmethod
    def _default_pipeline() -> Callable[..., PipelineOutcome]:
        from main import run_pipeline  # graph modules build LLM clients at import time

        return run_pipeline

    @staticmethod
    def _write_test_outputs(run_dir: Path, updates: StateUpdateWriter) -> None:
        (run_dir / "baseline_tests.txt").write_text(updates.baseline_output, encoding="utf-8")
        for iteration, output in sorted(updates.validation_outputs.items()):
            (run_dir / f"test_output_iter{iteration}.txt").write_text(output, encoding="utf-8")

    def _write_post_run_artifacts(
        self,
        subject: Subject,
        source: Path,
        target: Path,
        run_dir: Path,
        updates: StateUpdateWriter,
        required_rows: list[UsageRow],
        record: dict[str, Any],
        outcome: PipelineOutcome | None,
    ) -> None:
        manifest_rows = relative_manifest_rows(updates.manifest_rows, target)
        (run_dir / "manifest.json").write_text(
            json.dumps({"search_summary": updates.manifest_summary, "occurrences": manifest_rows}, indent=2),
            encoding="utf-8",
        )
        diff_text = subprocess.run(["git", "diff", "HEAD"], cwd=target, capture_output=True, text=True).stdout
        (run_dir / "agent.diff").write_text(diff_text, encoding="utf-8")

        residual_rows: list[UsageRow] = []
        try:
            residual_rows = codeql_usage_rows(target, subject.ecosystem, subject.migration.outgoing, self._codeql_dir(subject, "post"))
            write_rows_csv(residual_rows, run_dir / "R_post.csv")
        except Exception as exc:
            record["r_post_error"] = f"{type(exc).__name__}: {exc}"
            self._journal.log("r_post_failed", run_id=record["run_id"], error=record["r_post_error"])

        twin_versions = self._sboms(source, target, run_dir, record)
        tests_pass = bool(outcome and outcome.succeeded)
        final_iteration = max(updates.validation_outputs) if updates.validation_outputs else None
        scores = score_run(
            ecosystem=subject.ecosystem,
            migration_type=subject.migration.migration_type,
            required_rows=required_rows,
            residual_rows=residual_rows,
            manifest_rows=manifest_rows,
            diff_text=diff_text,
            tests_pass=tests_pass,
            baseline_output=updates.baseline_output,
            final_output=updates.validation_outputs.get(final_iteration, "") if final_iteration is not None else "",
            twin_versions=twin_versions,
            upgraded={name: (c.from_version, c.to_version) for name, c in subject.sbom_diff().upgraded.items()},
        )
        outcome_payload = scores.model_dump(mode="json")
        outcome_payload["security"] = self._security(subject, run_dir, scores, record)
        (run_dir / "outcome.json").write_text(json.dumps(outcome_payload, indent=2, default=str), encoding="utf-8")

    def _sboms(self, source: Path, target: Path, run_dir: Path, record: dict[str, Any]) -> dict[str, str] | None:
        """Environment SBOMs of both trees; None for the twin when Trivy is unavailable or fails."""
        try:
            if not generate_sbom(source, run_dir / "sbom_source.json"):
                record["sbom_note"] = "trivy not installed; SBOM columns skipped"
                return None
            generate_sbom(target, run_dir / "sbom_twin.json")
            return sbom_components(run_dir / "sbom_twin.json")
        except Exception as exc:
            record["sbom_error"] = f"{type(exc).__name__}: {exc}"
            return None

    def _security(self, subject: Subject, run_dir: Path, scores: RunScores, record: dict[str, Any]) -> dict[str, Any] | None:
        source_path, twin_path = run_dir / "sbom_source.json", run_dir / "sbom_twin.json"
        if not (source_path.exists() and twin_path.exists()):
            return None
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
            record["security_error"] = f"{type(exc).__name__}: {exc}"
            return None

