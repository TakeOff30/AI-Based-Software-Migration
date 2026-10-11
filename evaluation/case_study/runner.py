"""Execute one subject, one repetition at a time, and save everything.

A run never overwrites another. Every artifact a reader may need to explain the
outcome is written even when the pipeline crashes: the trace, every state update,
the diff, the manifest, both CodeQL passes, the SBOMs and the scores.

"Tests pass" is decided by the harness, not by the pipeline: after the pipeline
stops, the full suite runs once more on the migrated tree (the oracle run). The
pipeline's own retry rounds may run a shortened suite (`round_maxfail`).
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tarfile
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
from tools import execution, knowledge
from tools.search_backend import LiveDDGSBackend, RecordedSearchBackend, set_search_backend

from .measure import codeql_usage_rows, dangling_uses, ecosystem_object, measure_subject, read_rows_csv, write_rows_csv
from .scoring import RunScores, UsageRow, score_run
from .security import RiskScorer, generate_sbom, sbom_components, security_delta, write_pip_sbom
from .study import Journal
from .subject import Subject, SubjectMeasurement, Tier, TierThresholds, assign_tier
from .trace import TraceCallbackHandler, TraceRecorder

TERMINATION_REASONS = (
    "success",
    "pipeline_abort",
    "max_retries",
    "llm_budget",
    "recursion_limit",
    "test_timeout",
    "llm_timeout",
    "harness_error",
    "infra_fail",
)
#: Marker `tools.execution.run_tests` writes when the test command hit its timeout.
_TEST_TIMEOUT_MARKER = "test run timed out after"
#: Environment variable the subject images read to stop a retry round after N failures.
ROUND_MAXFAIL_ENV = "CASE_STUDY_MAXFAIL"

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


def _provider_failure(error: BaseException) -> bool:
    """The model provider refused or failed the call (quota, overload, network): rerun the run."""
    from utils.agent_middleware import is_retryable_model_error

    return isinstance(error, Exception) and (is_retryable_model_error(error) or type(error).__name__ == "ResponseError")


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
        return "harness_error"
    if test_timed_out:
        return "test_timeout"
    if outcome is None or outcome.outcome is None:
        return "harness_error"
    result = outcome.outcome
    if result.status == "success":
        return "success"
    if result.budget_exceeded == "fixer_iterations":
        return "max_retries"
    if result.budget_exceeded == "llm_calls":
        return "llm_budget"
    if "recursion limit" in (result.abort_reason or "").lower():
        return "recursion_limit"
    return "pipeline_abort"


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
    #: Retry rounds stop after this many failures; the baseline and the oracle run never do.
    round_maxfail: int | None = 25
    model: str = field(default_factory=lambda: os.getenv("MODEL", "unknown"))
    #: Recorded per run: the same weights served by another provider are another setup.
    provider: str = "unknown"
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

    def untouched_checkout(self, subject: Subject) -> Path:
        """The base commit without the setup patches: the environment before the developer's change."""
        tree = self._s.workspace_dir / subject.id / "untouched" / subject.checkout_name
        if not tree.exists():
            archive = subprocess.run(
                ["git", "archive", "--format=tar", "HEAD"], cwd=self.source_checkout(subject), check=True, capture_output=True
            ).stdout
            tree.mkdir(parents=True)
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(tree, filter="data")
        return tree

    def prepare(self, subject: Subject, subject_path: Path) -> tuple[SubjectMeasurement, list[UsageRow], Tier]:
        """Measure the subject on its untouched tree; writes <id>.measured.json and <id>.R_pre.csv."""
        source = self.source_checkout(subject)
        rows_path = subject_path.with_suffix(".R_pre.csv")
        measured_path = subject_path.with_suffix(".measured.json")
        if rows_path.exists() and measured_path.exists():
            measurement = SubjectMeasurement.read(measured_path)
            rows = read_rows_csv(rows_path)
        else:
            rows = self._outgoing_uses(subject, source, "pre")
            write_rows_csv(rows, rows_path)
            measurement = measure_subject(subject, source, rows)
            measurement.write(measured_path)
        tier = assign_tier(measurement, self._s.thresholds)
        self._journal.log("measured", subject=subject.id, tier=tier, **measurement.model_dump(exclude={"subject_id"}))
        return measurement, rows, tier

    def _outgoing_uses(self, subject: Subject, tree: Path, label: str) -> list[UsageRow]:
        """CodeQL uses of the outgoing library in `tree`, restricted to the subject's scope."""
        rows = codeql_usage_rows(tree, subject.ecosystem, subject.migration.outgoing, self._codeql_dir(subject, label))
        return [row for row in rows if subject.migration.in_scope(row.file)]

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

    def _test_command(
        self, subject: Subject, target: Path, image: str | None, *, env: dict[str, str] | None = None, command: str | None = None
    ) -> str:
        env = env or {}
        command = subject.build.test_command if command is None else command
        if image is None:
            prefix = " ".join(f"{key}={value}" for key, value in env.items())
            return f"{prefix} {command}".strip()
        flags = "".join(f" -e {key}={value}" for key, value in env.items())
        docker = (
            f"docker run --rm --network {subject.build.network} --user {_CURRENT_UID_GID}{flags}"
            f" -v {target.resolve()}:{subject.build.workdir} {image}"
        )
        if command:
            docker += f" sh -c {json.dumps(command)}"
        return docker

    def _round_env(self) -> dict[str, str]:
        return {ROUND_MAXFAIL_ENV: str(self._s.round_maxfail)} if self._s.round_maxfail else {}

    def _spec(self, subject: Subject, source: Path, target: Path, image: str | None) -> MigrationSpec:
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
            test_edit_policy=subject.migration.test_edit_policy,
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
        updates = StateUpdateWriter(run_dir)
        recorder = TraceRecorder(run_dir, run_id=run_id)
        source = self.source_checkout(subject)
        target: Path | None = None
        try:
            target = self._fresh_target(subject, rep)
            image = self._build_image(subject, target)
            self._freeze_lookups(subject)
            spec = self._spec(subject, source, target, image)
            pipeline = self._s.pipeline or self._default_pipeline()
            outcome = pipeline(spec, callbacks=[TraceCallbackHandler(recorder)], on_update=updates)
        except BaseException as exc:  # every failure is data; the artifacts must still be written
            error = exc
            (run_dir / "error.txt").write_text("".join(traceback.format_exception(exc)), encoding="utf-8")
        finally:
            record["wall_time_s"] = round(time.monotonic() - started, 1)
            record["finished_at"] = _now()

        rounds = [r for r in recorder.records() if r.get("kind") == "test_round"]
        round_timed_out = bool(rounds) and _TEST_TIMEOUT_MARKER in str(rounds[-1].get("output_tail") or "").lower()
        reason = termination_reason(outcome, error, test_timed_out=round_timed_out)
        if updates.baseline_timed_out:
            reason = "infra_fail"
        result = outcome.outcome if outcome else None
        record["termination_reason"] = reason
        record["error"] = None if error is None else f"{type(error).__name__}: {error}"
        record["iterations"] = result.fixer_iterations if result else 0
        record["test_rounds"] = len(rounds)
        record["outcome"] = result.status if result else None
        record["abort_reason"] = result.abort_reason if result else None
        record["budget_exceeded"] = result.budget_exceeded if result else None
        record["pipeline_tests_passed"] = result.tests_passed if result else None
        record["llm_calls"] = result.llm_calls if result else None

        self._write_baseline_output(run_dir, updates)
        if target is not None:
            oracle = self._oracle_run(subject, target, image, run_dir, record)
            self._write_post_run_artifacts(subject, source, target, image, run_dir, updates, required_rows, record, outcome, oracle)
        (run_dir / "run.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
        self._journal.log("run_finished", run_id=run_id, termination_reason=reason, wall_time_s=record["wall_time_s"])
        if image:
            subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
        return record

    def _oracle_run(
        self, subject: Subject, target: Path, image: str | None, run_dir: Path, record: dict[str, Any]
    ) -> dict[str, Any]:
        """The full suite on the migrated tree, run by the harness: the only source of 'tests pass'."""
        started = time.monotonic()
        result = execution.run_tests(
            self._test_command(subject, target, image),
            str(target),
            timeout_seconds=subject.build.test_timeout_s,
            truncate_tail_lines=None,
        )
        output = str(result.get("raw_output") or result.get("message") or "")
        (run_dir / "final_tests.txt").write_text(output, encoding="utf-8")
        record["oracle_wall_time_s"] = round(time.monotonic() - started, 1)
        record["oracle_timed_out"] = _TEST_TIMEOUT_MARKER in output.lower()
        if record["oracle_timed_out"]:
            self._journal.log("oracle_timeout", run_id=record["run_id"])
        return {"passed": bool(result.get("passed")), "output": output}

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
        image: str | None,
        run_dir: Path,
        updates: StateUpdateWriter,
        required_rows: list[UsageRow],
        record: dict[str, Any],
        outcome: PipelineOutcome | None,
        oracle: dict[str, Any],
    ) -> None:
        manifest = outcome.occurrence_manifest if outcome else None
        manifest_rows = relative_manifest_rows(
            [o.model_dump(mode="json") for o in manifest.occurrences] if manifest else [], target
        )
        (run_dir / "manifest.json").write_text(
            json.dumps({"search_summary": manifest.search_summary if manifest else None, "occurrences": manifest_rows}, indent=2),
            encoding="utf-8",
        )
        diff_text = subprocess.run(["git", "diff", "HEAD"], cwd=target, capture_output=True, text=True).stdout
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

        twin_versions = self._sboms(subject, target, image, run_dir, record)
        scores = score_run(
            ecosystem=subject.ecosystem,
            migration_type=subject.migration.migration_type,
            required_rows=required_rows,
            residual_rows=residual_rows,
            manifest_rows=manifest_rows,
            diff_text=diff_text,
            tests_pass=oracle["passed"],
            baseline_output=updates.baseline_output,
            final_output=oracle["output"],
            twin_versions=twin_versions,
            upgraded={name: (c.from_version, c.to_version) for name, c in subject.sbom_diff().upgraded.items()},
            reference_tests=subject.build.reference_tests,
        )
        outcome_payload = scores.model_dump(mode="json")
        outcome_payload["security"] = self._security(subject, run_dir, scores, record)
        (run_dir / "outcome.json").write_text(json.dumps(outcome_payload, indent=2, default=str), encoding="utf-8")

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
                    write_pip_sbom(listed.stdout, run_dir / name)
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

