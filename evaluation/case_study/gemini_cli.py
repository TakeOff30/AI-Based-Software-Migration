"""Gemini CLI as the single-agent arm of the case study.

It gets the same migration, the same container and the same scoring as the pipeline, and is
plugged in through `RunnerSettings.pipeline`:

```
baseline tests in the subject image            -> on_update("baseline_tests", ...)
image = subject image + pinned Gemini CLI        (gemini_cli/Dockerfile)
gemini -p <task> --yolo -o stream-json           in that image, target mounted, settings below
trace: one llm_call per telemetry api_response, one tool_call per tool_use/tool_result
test edits: restore each changed test file, re-apply it through TestEditGate
PipelineOutcome                                  exit 0 -> success, exit 53 -> turn cap (llm_budget)
```
"""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from graph.deep_orchestrator import _substitution_task
from graph.test_edit_gate import FORBIDDEN_MESSAGE, HARNESS_RULE, TestEditGate
from models import MigrationOutcome, PatchResult, PipelineOutcome
from models.input_layer import MigrationSpec
from models.testing import TestEditRecord
from tools import execution
from utils.source_paths import is_test_path

from .subject import Subject
from .trace import TraceCallbackHandler, TraceRecorder

#: Must match ARG GEMINI_CLI_VERSION in gemini_cli/Dockerfile; recorded in study.json.
GEMINI_CLI_VERSION = "0.63.0"
NODE = "gemini-cli"
DOCKERFILE = Path(__file__).parent / "gemini_cli" / "Dockerfile"
#: Matches the pipeline's 500 LLM calls: in headless mode a session turn is one model request.
DEFAULT_MAX_TURNS = 500
#: Exit code of a headless run that hit `model.maxSessionTurns`.
EXIT_TURN_LIMIT = 53
API_RESPONSE_EVENT = "gemini_cli.api_response"
API_ERROR_EVENT = "gemini_cli.api_error"
#: Inside the image HOME is /tmp, so this is ~/.gemini: settings in, telemetry and session logs out.
GEMINI_HOME = "/tmp/.gemini"


def render_task(spec: MigrationSpec, *, test_command: str, baseline_output: str) -> str:
    """The migration as the orchestrator is told it, with nothing the pipeline's agents compute."""
    facts = _substitution_task(spec) or {
        "migration_task": {"type": spec.migration_type, "changed_packages": sorted(spec.sbom_diff.all_changed_packages)}
    }
    task = facts["migration_task"]
    statement = f"Replace {', '.join(task['replace'])} with {', '.join(task['with'])}." if "replace" in task else (
        "Migrate the code to the changed dependencies."
    )
    scope = ", ".join(spec.scan_paths) if spec.scan_paths else "the whole repository"
    test_rule = HARNESS_RULE if spec.test_edit_policy == "harness_only" else FORBIDDEN_MESSAGE
    baseline_tail = "\n".join(baseline_output.strip().splitlines()[-40:])
    return "\n\n".join([
        "You are migrating the Python repository in the current directory. You work unattended: never "
        "ask a question; stop when the migration is done or you cannot make further progress.",
        f"{statement} The project's dependencies have already been changed:\n{json.dumps(facts, indent=2)}",
        f"Change production code under: {scope}.",
        f"Run the test suite with: {test_command}\nIt currently fails; the end of its output:\n{baseline_tail}",
        f"Test files: {test_rule} Test-file edits that break this rule are reverted after the run.",
        "The migration is done when no use of the replaced libraries remains in that code and the test suite passes.",
    ])


def settings(model: str, max_turns: int) -> dict[str, Any]:
    """~/.gemini/settings.json for one run."""
    return {
        "model": {"name": model, "maxSessionTurns": max_turns},
        # A single agent: no subagents.
        "experimental": {"enableAgents": False},
        "general": {"enableAutoUpdate": False, "enableAutoUpdateNotification": False},
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": True, "target": "local", "outfile": f"{GEMINI_HOME}/telemetry.log", "logPrompts": False},
    }


def auto_loaded_instruction_files(target: Path) -> list[str]:
    """GEMINI.md files Gemini CLI would load into its context on its own, repo-relative.

    0.63.0 searches upward from the working directory and downward through the tree, and
    `context.fileName` only adds names to GEMINI.md, so the subject's setup must remove them.
    """
    return sorted(
        path.relative_to(target).as_posix()
        for path in target.rglob("GEMINI.md")
        if ".git" not in path.relative_to(target).parts
    )


def trace_records(stream_lines: Iterable[str], telemetry_text: str) -> list[dict[str, Any]]:
    """Trace records from the CLI's stream-json output and its local telemetry file."""
    events = [_json_or_none(line) for line in stream_lines]
    events = [e for e in events if isinstance(e, dict)]
    records = _tool_calls(events)
    calls = [_llm_call(i, a) for i, a in enumerate(_telemetry_attributes(telemetry_text))]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is not None:
        if not calls:
            calls = [_aggregate_call(result)]
        elif unlogged := _unlogged_call(result, calls):
            calls.append(unlogged)
    return calls + records


def keep_oracle_safe_test_edits(spec: MigrationSpec) -> list[TestEditRecord]:
    """Hold the CLI's test edits to the pipeline's rule: keep oracle-safe ones, restore the rest.

    The target is a git checkout whose HEAD is the tree the run started from.
    """
    target = Path(spec.target_repo_path)
    gate = TestEditGate(spec, wave=1)
    deleted: list[TestEditRecord] = []
    for relative in _changed_paths(target):
        if not is_test_path(Path(relative), spec.ecosystem):
            continue
        path = target / relative
        original = _git_show(target, relative)
        edited = path.read_text(encoding="utf-8") if path.is_file() else None
        diff = "".join(difflib.unified_diff((original or "").splitlines(True), (edited or "").splitlines(True), relative, relative))
        if edited is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(original or "", encoding="utf-8")
            deleted.append(TestEditRecord(wave=1, file_path=relative, verdict="rejected", reasons=["test_file_deleted"],
                                          details=[f"{relative} was deleted; restored"], diff=diff))
            continue
        if original is None:
            path.unlink()
        else:
            path.write_text(original, encoding="utf-8")
        gate.guard(path, diff, lambda path=path, edited=edited: _write(path, edited))
    return gate.records + deleted


class GeminiCliHarness:
    """A `RunnerSettings.pipeline` that runs Gemini CLI instead of the orchestrator."""

    def __init__(self, subject: Subject, *, model: str, max_turns: int = DEFAULT_MAX_TURNS,
                 timeout_s: int | None = None) -> None:
        self._subject = subject
        self._model = model
        self._max_turns = max_turns
        self._timeout_s = timeout_s or int(os.getenv("GEMINI_CLI_TIMEOUT_S", "10800"))

    def __call__(self, spec: MigrationSpec, *, callbacks: list[Any], on_update: Any) -> PipelineOutcome:
        started = time.monotonic()
        recorder = next(c.recorder for c in callbacks if isinstance(c, TraceCallbackHandler))
        baseline = execution.run_tests(spec.test_command, str(spec.target_repo_path), timeout_seconds=spec.test_timeout_s,
                                       truncate_tail_lines=None)
        baseline_output = str(baseline.get("raw_output") or baseline.get("message") or "")
        on_update("baseline_tests", {"blackboard": {"baseline": {
            "status": "success" if baseline.get("passed") else "failure",
            "passed": bool(baseline.get("passed")), "raw_output_tail": baseline_output}}})

        if found := auto_loaded_instruction_files(Path(spec.target_repo_path)):
            raise RuntimeError(f"Gemini CLI would load {found} as instructions; remove them in the subject's setup patch")
        image = self._build_image()
        try:
            exit_code, stream = self._run_cli(spec, recorder, render_task(
                spec, test_command=self._subject.build.test_command, baseline_output=baseline_output))
        finally:
            subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
        artifacts = recorder.run_dir / "gemini_cli"
        telemetry = artifacts / "telemetry.log"
        records = trace_records(stream, telemetry.read_text(encoding="utf-8", errors="replace") if telemetry.is_file() else "")
        for record in records:
            recorder.record({"iteration": 0, "step": None, **record})
        calls = [r for r in records if r["kind"] == "llm_call"]
        test_edits = keep_oracle_safe_test_edits(spec)
        return PipelineOutcome(
            outcome=self._outcome(exit_code, stream, calls),
            duration_seconds=time.monotonic() - started,
            test_edit_policy=spec.test_edit_policy,
            test_edits=test_edits,
        )

    def _image(self) -> str:
        return f"case_study_{self._subject.id}_gemini_cli".lower()

    def _build_image(self) -> str:
        """The subject's test image (built by the runner) plus the pinned CLI."""
        base = f"case_study_{self._subject.id}".lower()
        proc = subprocess.run(
            ["docker", "build", "--network=host", "-f", str(DOCKERFILE), "--build-arg", f"BASE={base}",
             "--build-arg", f"GEMINI_CLI_VERSION={GEMINI_CLI_VERSION}", "-t", self._image(), str(DOCKERFILE.parent)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker build failed for the Gemini CLI image:\n{proc.stdout}\n{proc.stderr}")
        return self._image()

    def _run_cli(self, spec: MigrationSpec, recorder: TraceRecorder, task: str) -> tuple[int, list[str]]:
        artifacts = recorder.run_dir / "gemini_cli"
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "settings.json").write_text(json.dumps(settings(self._model, self._max_turns), indent=2), encoding="utf-8")
        (artifacts / "task.txt").write_text(task, encoding="utf-8")
        build = self._subject.build
        command = [
            "docker", "run", "--rm", "--network", build.network, "--user", f"{os.getuid()}:{os.getgid()}",
            "-e", "GEMINI_API_KEY", "-e", "GEMINI_CLI_TRUST_WORKSPACE=true",
            "-v", f"{Path(spec.target_repo_path).resolve()}:{build.workdir}", "-v", f"{artifacts.resolve()}:{GEMINI_HOME}",
            "-w", build.workdir, self._image(),
            "gemini", "-p", task, "-m", self._model, "--yolo", "--output-format", "stream-json",
        ]
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=self._timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"Gemini CLI timed out after {self._timeout_s}s") from exc
        (artifacts / "stream.jsonl").write_text(proc.stdout, encoding="utf-8")
        (artifacts / "stderr.txt").write_text(proc.stderr, encoding="utf-8")
        return proc.returncode, proc.stdout.splitlines()

    def _outcome(self, exit_code: int, stream: list[str], calls: list[dict[str, Any]]) -> MigrationOutcome:
        result = next((e for e in map(_json_or_none, reversed(stream)) if isinstance(e, dict) and e.get("type") == "result"), {})
        if exit_code not in (0, EXIT_TURN_LIMIT):
            # API failures and bad arguments are infrastructure: the runner labels them for a rerun.
            error = (result.get("error") or {}).get("message") or "no result event"
            raise RuntimeError(f"Gemini CLI exited {exit_code}: {error}")
        hit_cap = exit_code == EXIT_TURN_LIMIT
        return MigrationOutcome(
            status="abort" if hit_cap else "success",
            # The CLI makes no test claim; the harness's oracle run decides "tests pass".
            tests_passed=False,
            abort_reason=f"Gemini CLI turn limit ({self._max_turns}) reached" if hit_cap else None,
            wave=1, reviewer_rounds=0, fixer_iterations=0,
            llm_calls=len(calls),
            input_tokens=sum(c["tokens_in"] for c in calls),
            output_tokens=sum(c["tokens_out"] for c in calls),
            budget_exceeded="llm_calls" if hit_cap else None,
            llm_calls_limit=self._max_turns, fixer_iterations_limit=0,
        )


def _json_or_none(line: str) -> Any:
    try:
        return json.loads(line)
    except (TypeError, ValueError):
        return None


def _telemetry_attributes(text: str) -> list[dict[str, Any]]:
    """`attributes` of every api_response / api_error log record, in file order.

    The local exporter writes JSON objects back to back (pretty-printed, not one per line).
    """
    decoder, found, index = json.JSONDecoder(), [], 0
    while True:
        start = text.find("{", index)
        if start < 0:
            return found
        try:
            obj, index = decoder.raw_decode(text, start)
        except ValueError:
            index = start + 1
            continue
        found.extend(_api_events(obj))


def _api_events(obj: Any) -> list[dict[str, Any]]:
    if isinstance(obj, dict):
        if obj.get("event.name") in (API_RESPONSE_EVENT, API_ERROR_EVENT):
            return [obj]
        return [event for value in obj.values() for event in _api_events(value)]
    if isinstance(obj, list):
        return [event for value in obj for event in _api_events(value)]
    return []


def _llm_call(index: int, attributes: dict[str, Any]) -> dict[str, Any]:
    tokens_in = int(attributes.get("input_token_count") or 0)
    thoughts = int(attributes.get("thoughts_token_count") or 0)
    # Thinking is billed as output; the pipeline's Gemini client counts it the same way.
    tokens_out = int(attributes.get("output_token_count") or 0) + thoughts
    record = {
        "kind": "llm_call",
        "call_id": f"{attributes.get('prompt_id') or 'call'}-{index}",
        "node": NODE,
        "started_at": attributes.get("event.timestamp"),
        "latency_ms": int(attributes.get("duration_ms") or 0),
        "ok": attributes.get("event.name") == API_RESPONSE_EVENT,
        "served_model": attributes.get("model"),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_cached": int(attributes.get("cached_content_token_count") or 0),
        "tokens_reasoning": thoughts,
        "tokens_total": tokens_in + tokens_out,
    }
    if not record["ok"]:
        record["error"] = attributes.get("error")
    return record


def _aggregate_call(result: dict[str, Any]) -> dict[str, Any]:
    stats = result.get("stats") or {}
    tokens_in, tokens_out = int(stats.get("input_tokens") or 0), int(stats.get("output_tokens") or 0)
    return {
        "kind": "llm_call", "call_id": "gemini-cli-total", "node": NODE, "started_at": result.get("timestamp"),
        "latency_ms": int(stats.get("duration_ms") or 0), "ok": result.get("status") == "success",
        "served_model": None, "tokens_in": tokens_in, "tokens_out": tokens_out,
        "tokens_cached": int(stats.get("cached") or 0), "tokens_reasoning": 0, "tokens_total": tokens_in + tokens_out,
        "aggregate": True,
    }


def _unlogged_call(result: dict[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Tokens the result event counts that no telemetry record has: a call cut off at exit."""
    stats = result.get("stats") or {}
    missing_in = int(stats.get("input_tokens") or 0) - sum(c["tokens_in"] for c in calls)
    # The result's output excludes thinking; the records count it in tokens_out.
    missing_out = int(stats.get("output_tokens") or 0) - sum(c["tokens_out"] - c["tokens_reasoning"] for c in calls)
    missing_cached = int(stats.get("cached") or 0) - sum(c["tokens_cached"] for c in calls)
    # A call that never reached the telemetry always had a prompt.
    if missing_in <= 0:
        return None
    tokens_in, tokens_out = max(missing_in, 0), max(missing_out, 0)
    return {
        "kind": "llm_call", "call_id": "gemini-cli-unlogged", "node": NODE, "started_at": result.get("timestamp"),
        "latency_ms": None, "ok": True, "served_model": None, "tokens_in": tokens_in, "tokens_out": tokens_out,
        "tokens_cached": max(missing_cached, 0), "tokens_reasoning": 0, "tokens_total": tokens_in + tokens_out,
        "unlogged": True,
    }


def _tool_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    uses = {e.get("tool_id"): e for e in events if e.get("type") == "tool_use"}
    records = []
    for result in (e for e in events if e.get("type") == "tool_result"):
        use = uses.get(result.get("tool_id"), {})
        records.append({
            "kind": "tool_call", "call_id": str(result.get("tool_id")), "node": NODE,
            "started_at": use.get("timestamp"), "latency_ms": _millis_between(use.get("timestamp"), result.get("timestamp")),
            "ok": result.get("status") == "success", "tool_name": use.get("tool_name"),
            "input_chars": len(json.dumps(use.get("parameters") or {})), "output_chars": len(str(result.get("output") or "")),
        })
    return records


def _millis_between(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    parse = lambda value: datetime.fromisoformat(value.replace("Z", "+00:00"))  # noqa: E731
    return int((parse(end) - parse(start)).total_seconds() * 1000)


def _changed_paths(target: Path) -> list[str]:
    tracked = _git(target, "diff", "--name-only", "--no-renames", "HEAD").splitlines()
    untracked = _git(target, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted({p for p in tracked + untracked if p})


def _git_show(target: Path, relative: str) -> str | None:
    proc = subprocess.run(["git", "show", f"HEAD:{relative}"], cwd=target, capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else None


def _git(target: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=target, check=True, capture_output=True, text=True).stdout


def _write(path: Path, content: str) -> PatchResult:
    path.write_text(content, encoding="utf-8")
    return PatchResult(file_path=str(path), status="applied")
