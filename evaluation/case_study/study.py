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

from .subject import TierThresholds

STUDY_FILE = "study.json"
JOURNAL_FILE = "journal.jsonl"


class StudyConfig(BaseModel):
    study_id: str
    started_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    pipeline_git_sha: str
    pipeline_dirty: bool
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
    model_knowledge_cutoff: str | None = None
    prompt_hashes: dict[str, str]
    subject_hashes: dict[str, str] = Field(default_factory=dict)
    tier_thresholds: TierThresholds = Field(default_factory=TierThresholds)
    price_list: str | None = None
    #: Which arm runs the migration: the multi-agent pipeline or the single-agent Gemini CLI.
    harness: str = "pipeline"
    harness_version: str | None = None

    #: Everything a later run must reproduce. `started_at` and `served_model` are
    #: observations, `subject_hashes` may grow but never change an existing entry.
    HELD_FIXED: ClassVar[frozenset[str]] = frozenset(
        {
            "pipeline_git_sha",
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
            "model_knowledge_cutoff",
            "prompt_hashes",
            "tier_thresholds",
            "price_list",
            "harness",
            "harness_version",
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


class Journal:
    """Append-only event log for the study: reruns, deviations, decisions."""

    def __init__(self, study_dir: Path):
        self._path = study_dir / JOURNAL_FILE

    def log(self, event: str, **fields: object) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
