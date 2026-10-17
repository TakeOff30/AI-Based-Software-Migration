"""Checks that run after the image is built and before the first LLM call, for both arms.

A failed check ends the run as `infra_fail`: the measurement would be invalid, so no model call is spent.

1. The environment: in the subject image every target distribution is installed and each of its import
   roots imports from the installed files; every source distribution is gone and its import roots do
   not import. The roots come from the installed distribution (`case_study_env.import_roots`), not from
   the distribution name, and go into `MigrationSpec.target_import_roots`. For a Maven subject the
   environment is the tree's poms: `maven/case_study_env.sh` reads the scope modules' dependency tree in
   the image (target present, source gone) and takes a target's root package from its jar.
2. Web search: one known query through the configured live backend. The pipeline's research depends on
   it; the Gemini CLI uses its own search, so for that arm the result is only recorded.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from candidate_retrieval.snapshot import SnapshotMode

from .oracle import SUPPORT_DIR, environment_spec
from .subject import Subject

ENV_SCRIPT = SUPPORT_DIR / "case_study_env.py"
MAVEN_ENV_SCRIPT = SUPPORT_DIR / "maven" / "case_study_env.sh"
PROBE_QUERY = "python requests library documentation"
_TIMEOUT_S = 300


class EnvironmentCheck(BaseModel):
    ok: bool
    problems: list[str] = Field(default_factory=list)
    #: Target distribution -> the import roots it installs (`any-llm-sdk` -> [`any_llm`]).
    target_roots: dict[str, list[str]] = Field(default_factory=dict)
    skipped: str | None = None

    @property
    def import_roots(self) -> list[str]:
        return sorted({root for roots in self.target_roots.values() for root in roots})


def _environment_command(subject: Subject, image: str, tree: Path | None, spec: dict[str, list[str]]) -> tuple[list[str], str]:
    if subject.ecosystem != "maven":
        return ["docker", "run", "--rm", "-i", "--network", subject.build.network, image, "python", "-", json.dumps(spec)], \
            ENV_SCRIPT.read_text(encoding="utf-8")
    if tree is None:
        raise ValueError("a Maven subject's environment is its tree: pass the tree to check")
    return [
        "docker", "run", "--rm", "-i", "--network", subject.build.network, "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{tree.resolve()}:{subject.build.workdir}", "-w", subject.build.workdir, image,
        "sh", "-s", "--", " ".join(spec["target_distributions"]), " ".join(spec["source_distributions"]),
        ",".join(subject.migration.scope),
    ], MAVEN_ENV_SCRIPT.read_text(encoding="utf-8")


def check_environment(subject: Subject, image: str | None, tree: Path | None = None) -> EnvironmentCheck:
    spec = environment_spec(subject)
    if image is None:
        return EnvironmentCheck(ok=True, skipped="no test image: the tests run on the host")
    if not any(spec.values()):
        return EnvironmentCheck(ok=True, skipped="not a substitution: no target or source library to check")
    command, script = _environment_command(subject, image, tree, spec)
    try:
        proc = subprocess.run(command, input=script, capture_output=True, text=True, timeout=_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return EnvironmentCheck(ok=False, problems=[f"environment check timed out after {_TIMEOUT_S}s"])
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return EnvironmentCheck(ok=False, problems=[f"environment check failed (exit {proc.returncode}): {proc.stderr[-2000:]}"])
    return EnvironmentCheck(ok=not result["problems"], problems=result["problems"], target_roots=result["target_roots"])


def probe_search(snapshot_mode: SnapshotMode, backend_factory: Callable[[], Any] | None = None) -> dict[str, Any]:
    """One known query through the live backend; `ok` when it returned at least one hit."""
    if snapshot_mode == SnapshotMode.REPLAY:
        return {"status": "skipped", "reason": "replay mode answers only from the snapshot"}
    if backend_factory is None:
        from tools.search_backend import LiveDDGSBackend

        backend_factory = LiveDDGSBackend
    try:
        backend = backend_factory()
        hits = backend.search(PROBE_QUERY, 5)
    except Exception as exc:
        return {"status": "failed", "query": PROBE_QUERY, "error": f"{type(exc).__name__}: {exc}"}
    configured = getattr(type(backend), "configured_backends", None)
    return {
        "status": "ok" if hits else "failed",
        "query": PROBE_QUERY,
        "hits": len(hits),
        "backends": configured() if callable(configured) else None,
    }
