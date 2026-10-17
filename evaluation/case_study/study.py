"""The frozen configuration of one study, and its journal.

"Held fixed" is a check, not a promise: the first run writes `study.json`, every
later run must match it on the held-fixed fields or the runner refuses to start.
The journal is the chain of evidence: one line per event a reader may ask about.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from typing import ClassVar

from pydantic import BaseModel, Field

from .subject import Subject, TierThresholds

STUDY_FILE = "study.json"
JOURNAL_FILE = "journal.jsonl"


class StudyConfig(BaseModel):
    study_id: str
    started_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    pipeline_git_sha: str
    pipeline_dirty: bool
    #: sha256 of the uncommitted pipeline changes (saved next to study.json); None for a clean tree.
    pipeline_dirty_diff_sha256: str | None = None
    model: str
    provider: str
    #: The model id the provider actually served, observed during the pilot.
    served_model: str | None = None
    temperatures: dict[str, float]
    max_retries: int
    #: The orchestrator's hard caps (`[budget]` in pipeline.toml): LLM calls and fixer passes.
    budget_limits: dict[str, int] = Field(default_factory=dict)
    #: Retry rounds stop after this many test failures; None runs the full suite every round.
    round_maxfail: int | None = None
    #: Output-token caps and recursion limits of the agents, read from the environment
    #: (`FIXER_NUM_PREDICT`, `ORCHESTRATOR_RECURSION_LIMIT`, ...). None = no cap.
    agent_limits: dict[str, int | None] = Field(default_factory=dict)
    #: Environment variables the run CLI sets for every run (`run.CASE_STUDY_PROFILE`):
    #: budget, output guard, search engines and pacing, reasoning mode.
    environment_profile: dict[str, str] = Field(default_factory=dict)
    #: `--reasoning`: on, off, or the provider default (`LLM_REASONING`).
    llm_reasoning: str = "default"
    code_retrieval_limits: dict[str, int]
    snapshot_id: str
    #: live, record or replay: whether lookups hit the web, are recorded, or come only from the snapshot.
    snapshot_mode: str = "record"
    model_knowledge_cutoff: str | None = None
    #: Sampling each agent actually runs with (`temperature`, `top_p`; None = provider default).
    sampling: dict[str, dict[str, float | None]] = Field(default_factory=dict)
    prompt_hashes: dict[str, str]
    subject_hashes: dict[str, str] = Field(default_factory=dict)
    tier_thresholds: TierThresholds = Field(default_factory=TierThresholds)
    price_list: str | None = None
    #: Which arm runs the migration: the multi-agent pipeline or the single-agent Gemini CLI.
    harness: str = "pipeline"
    harness_version: str | None = None
    #: Gemini CLI only: session turn cap and wall-clock cap of one CLI run.
    max_turns: int | None = None
    cli_timeout_s: int | None = None

    #: Everything a later run must reproduce. `started_at` and `served_model` are
    #: observations, `subject_hashes` may grow but never change an existing entry.
    HELD_FIXED: ClassVar[frozenset[str]] = frozenset(
        {
            "pipeline_git_sha",
            "pipeline_dirty_diff_sha256",
            "model",
            "provider",
            "temperatures",
            "max_retries",
            "budget_limits",
            "round_maxfail",
            "agent_limits",
            "environment_profile",
            "llm_reasoning",
            "code_retrieval_limits",
            "snapshot_id",
            "snapshot_mode",
            "model_knowledge_cutoff",
            "sampling",
            "prompt_hashes",
            "tier_thresholds",
            "price_list",
            "harness",
            "harness_version",
            "max_turns",
            "cli_timeout_s",
        }
    )


class StudyConfigMismatch(RuntimeError):
    """A run was started with a configuration that differs from the frozen study."""


def _differences(frozen: StudyConfig, current: StudyConfig) -> list[str]:
    frozen_dump = frozen.model_dump()
    current_dump = current.model_dump()
    changed = [
        f"{name}: frozen={frozen_dump[name]!r} current={current_dump[name]!r}"
        for name in sorted(StudyConfig.HELD_FIXED)
        if frozen_dump[name] != current_dump[name]
    ]
    for subject_id, digest in current.subject_hashes.items():
        frozen_digest = frozen.subject_hashes.get(subject_id)
        if frozen_digest is not None and frozen_digest != digest:
            changed.append(f"subject {subject_id}: file changed since the freeze")
    return changed


def freeze_or_verify(study_dir: Path, current: StudyConfig) -> StudyConfig:
    """Write `study.json` on the first run; on later runs refuse any held-fixed change.

    Returns the frozen configuration (with any newly seen subjects added).
    """
    study_dir.mkdir(parents=True, exist_ok=True)
    path = study_dir / STUDY_FILE
    if not path.exists():
        path.write_text(current.model_dump_json(indent=2), encoding="utf-8")
        return current

    frozen = StudyConfig.model_validate_json(path.read_text(encoding="utf-8"))
    differences = _differences(frozen, current)
    if differences:
        raise StudyConfigMismatch(
            f"{path} was frozen with a different configuration. Start a new study id, or "
            "restore the frozen settings:\n  - " + "\n  - ".join(differences)
        )

    new_subjects = {k: v for k, v in current.subject_hashes.items() if k not in frozen.subject_hashes}
    if new_subjects:
        frozen = frozen.model_copy(update={"subject_hashes": {**frozen.subject_hashes, **new_subjects}})
        path.write_text(frozen.model_dump_json(indent=2), encoding="utf-8")
    return frozen


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def subject_digest(subject: Subject, subject_path: Path) -> str:
    """One digest over every file the subject references, names included, so any change shows."""
    base = subject_path.resolve().parent
    digest = hashlib.sha256()
    for path in sorted(subject.referenced_files(subject_path)):
        name = path.relative_to(base).as_posix() if path.is_relative_to(base) else path.as_posix()
        digest.update(f"{name}\0{file_sha256(path)}\n".encode("utf-8"))
    return digest.hexdigest()


def prompt_hashes(prompt_dir: Path) -> dict[str, str]:
    """One digest per prompt file, so a reworded prompt is visible as a config change."""
    return {p.name: file_sha256(p) for p in sorted(prompt_dir.glob("*.md"))}


def git_state(repo_root: Path) -> tuple[str, bool]:
    """(HEAD sha, working tree dirty?) of the pipeline being evaluated."""
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_root, check=True, capture_output=True, text=True
    ).stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo_root, check=True, capture_output=True, text=True
    ).stdout
    return sha, bool(status.strip())


def dirty_diff(repo_root: Path) -> str:
    """The uncommitted changes of the pipeline: tracked edits plus every untracked file, as one diff."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True).stdout

    untracked = git("ls-files", "--others", "--exclude-standard").splitlines()
    return git("diff", "HEAD", "--binary") + "".join(
        git("diff", "--no-index", "--binary", "/dev/null", name) for name in sorted(untracked)
    )


def save_dirty_diff(study_dir: Path, diff_text: str) -> str:
    """Write the diff as `pipeline_dirty-<sha12>.diff` in the study folder; returns its sha256."""
    digest = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
    study_dir.mkdir(parents=True, exist_ok=True)
    (study_dir / f"pipeline_dirty-{digest[:12]}.diff").write_text(diff_text, encoding="utf-8")
    return digest


class Journal:
    """Append-only event log for the study: reruns, deviations, decisions."""

    def __init__(self, study_dir: Path):
        self._path = study_dir / JOURNAL_FILE

    def log(self, event: str, **fields: object) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
