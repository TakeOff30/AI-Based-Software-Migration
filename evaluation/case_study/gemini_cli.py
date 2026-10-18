"""Gemini CLI as the single-agent arm of the case study.

It gets the same migration, the same container and the same scoring as the pipeline, and is
plugged in through `RunnerSettings.pipeline`:

```
baseline tests in the subject image                -> on_update("baseline_tests", ...)
image = the study's subject image + pinned CLI       (gemini_cli/Dockerfile), its version and image id recorded
gemini -p <task> --yolo --sandbox=false -o stream-json   in a named container, settings and policy below
    the task names a wrapper test command that runs no test in the CLI's container: it asks the harness,
    which checks the changed test files (the same TestEditGate, without applying anything) and runs the
    pipeline's round test command on the host, in a fresh subject container on the current tree; the
    wrapper prints the verdicts and the output and exits with the tests' exit code
the CLI image has no /opt/case_study/oracle: the CLI sees the oracle's output, never its source
timeout -> docker kill the container; the run ends as `cli_timeout`
finally: trace records, test rounds, test edits through TestEditGate (whatever the exit)
llm_call records: main-agent calls from the session log (deduplicated by message id, thinking counted
    as output), latency from telemetry; helper calls (loop detection, compression) from telemetry,
    each with its role and served model
the declared tool list (telemetry span `gen_ai.tool.definitions`) must not hold an excluded tool,
    else the run is a harness error
PipelineOutcome                                    exit 0 -> success, exit 53 -> turn cap (llm_budget)
```

Shell refusals: 0.63.0's yolo policy already allows every shell command (the policy file below only
freezes that). The refusals seen on the smoke run come from a check inside the shell tool that no
setting turns off: a command is denied ("Tool execution denied by policy.") when one of its flags, a
flag's value or a path-like token appeared in an earlier shell output (`| tail -n 50` after a "50").
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4

from graph.deep_orchestrator import _substitution_task
from graph.test_edit_gate import FORBIDDEN_MESSAGE, TEST_DATA_MESSAGE, TestEditGate, harness_rule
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
#: Emitted after each request with the sampling the request was sent with.
INFERENCE_DETAILS_EVENT = "gen_ai.client.inference.operation.details"
#: Attribute of the `llm_call` span holding the tools declared to the model.
TOOL_DEFINITIONS_ATTRIBUTE = "gen_ai.tool.definitions"
#: Inside the image HOME is /tmp, so this is ~/.gemini: settings in, telemetry and session logs out.
GEMINI_HOME = "/tmp/.gemini"
#: Tools 0.63.0 declares although subagents and skills are off: a subagent, a skill loader, plan mode.
EXCLUDED_TOOLS = ("invoke_agent", "activate_skill", "enter_plan_mode")
#: Read-only harness scripts inside the container, and the folder the test wrapper exchanges requests through.
HARNESS_DIR = "/opt/case_study_cli"
CHECKS_DIR = "/tmp/case_study_checks"
TEST_WRAPPER = f"{HARNESS_DIR}/run_tests.sh"
#: Seconds the wrapper waits on top of the test timeout (the install before the tests).
WRAPPER_WAIT_MARGIN_S = 300
#: Messages of a shell command the CLI refused: its taint check, and its command-substitution block.
DENIED_BY_POLICY = "Tool execution denied by policy"
COMMAND_SUBSTITUTION = "Command injection detected"
POLICY_FILE = "case_study.toml"
POLICY = """# Frozen for the case study: shell commands, redirection included, run without asking under yolo.
[[rule]]
toolName = "run_shell_command"
decision = "allow"
priority = 999
modes = ["yolo"]
allowRedirection = true
"""


def test_wrapper_script(*, wait_s: int) -> str:
    """The test command the CLI is given: the harness runs the tests outside the CLI's container."""
    return f"""# Case-study harness: the tests run in a fresh container on this tree, not in this shell.
id=$(date +%s%N)-$$
mkdir -p {CHECKS_DIR}/requests {CHECKS_DIR}/responses
touch {CHECKS_DIR}/requests/$id
i=0
while [ ! -f {CHECKS_DIR}/responses/$id.exit ] && [ $i -lt {wait_s * 2} ]; do sleep 0.5; i=$((i+1)); done
if [ ! -f {CHECKS_DIR}/responses/$id.exit ]; then echo "the harness did not answer within {wait_s}s"; exit 3; fi
cat {CHECKS_DIR}/responses/$id.out
exit $(cat {CHECKS_DIR}/responses/$id.exit)
"""


_LANGUAGE = {"pypi": "Python", "maven": "Java"}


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
    test_rule = harness_rule(spec.ecosystem) if spec.test_edit_policy == "harness_only" else FORBIDDEN_MESSAGE
    baseline_tail = "\n".join(baseline_output.strip().splitlines()[-40:])
    return "\n\n".join([
        f"You are migrating the {_LANGUAGE.get(spec.ecosystem, spec.ecosystem)} repository in the current directory. You work unattended: never "
        "ask a question; stop when the migration is done or you cannot make further progress.",
        f"{statement} The project's dependencies have already been changed:\n{json.dumps(facts, indent=2)}",
        f"Change production code under: {scope}.",
        f"Run the test suite with: {test_command}\nIt runs the tests in a fresh container on your working tree, so "
        "packages you install in your own shell do not reach them. It currently fails; the end of its output:\n"
        f"{baseline_tail}",
        f"Test files: {test_rule} Test-file edits that break this rule are reverted after the run; the test "
        "command prints the harness's verdict on each changed test file before the test output.",
        "The migration is done when no use of the replaced libraries remains in that code and the test suite passes.",
    ])


def settings(model: str, max_turns: int, *, max_output_tokens: int | None = None) -> dict[str, Any]:
    """~/.gemini/settings.json for one run: one agent, the pipeline's temperature and output cap.

    `modelConfigs.customOverrides` on the model's own alias is applied after the built-in override
    that sets temperature 1 on retries, so temperature 0 holds there too.
    """
    sampling: dict[str, Any] = {"temperature": 0}
    if max_output_tokens is not None:
        sampling["maxOutputTokens"] = max_output_tokens
    return {
        "model": {"name": model, "maxSessionTurns": max_turns},
        "modelConfigs": {
            "customOverrides": [{"match": {"model": model}, "modelConfig": {"generateContentConfig": sampling}}]
        },
        # `enableAgents: false` and `skills.enabled: false` leave invoke_agent and activate_skill declared.
        "tools": {"exclude": list(EXCLUDED_TOOLS)},
        "experimental": {"enableAgents": False},
        "skills": {"enabled": False},
        # The shell's child processes do not see GEMINI_API_KEY.
        "security": {"environmentVariableRedaction": {"enabled": True}},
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


def trace_records(stream_lines: Iterable[str], telemetry_text: str, session_text: str = "") -> list[dict[str, Any]]:
    """Trace records: llm calls from the session log and the telemetry, tool calls from the stream."""
    events = _stream_events(stream_lines)
    records = _tool_calls(events)
    telemetry = _telemetry_objects(telemetry_text)
    api_events = [a for a in telemetry if a.get("event.name") in (API_RESPONSE_EVENT, API_ERROR_EVENT)]
    calls = _session_calls(session_text, api_events) if session_text.strip() else []
    if calls:
        calls += [_llm_call(i, a) for i, a in enumerate(api_events) if not _is_main(a)]
    else:
        calls = [_llm_call(i, a) for i, a in enumerate(api_events)]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is not None:
        if not calls:
            calls = [_aggregate_call(result)]
        elif unlogged := _unlogged_call(result, calls):
            calls.append(unlogged)
    return calls + records


def shell_refusals(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Shell commands the CLI itself refused: its taint check ("denied by policy") and its command-substitution block."""
    commands = {
        e.get("tool_id"): str((e.get("parameters") or {}).get("command") or "")
        for e in events if e.get("type") == "tool_use" and e.get("tool_name") == "run_shell_command"
    }
    denied: list[str] = []
    substitution: list[str] = []
    for event in events:
        if event.get("type") != "tool_result" or event.get("tool_id") not in commands or event.get("status") != "error":
            continue
        message = str((event.get("error") or {}).get("message") or "")
        if DENIED_BY_POLICY in message:
            denied.append(commands[event["tool_id"]])
        elif COMMAND_SUBSTITUTION in message:
            substitution.append(commands[event["tool_id"]])
    refused = [c for c in commands.values() if c in denied or c in substitution]
    return {
        "count": len(denied) + len(substitution),
        "denied_by_policy": len(denied),
        "command_substitution": len(substitution),
        "commands": refused[:20],
    }


def declared_tools(telemetry_text: str) -> set[str]:
    """Names of every tool declared to the model in any request of the run."""
    names: set[str] = set()
    for attributes in _telemetry_objects(telemetry_text, key=TOOL_DEFINITIONS_ATTRIBUTE):
        try:
            definitions = json.loads(attributes[TOOL_DEFINITIONS_ATTRIBUTE])
        except (TypeError, ValueError):
            continue
        names.update(_declaration_names(definitions))
    return names


def check_declared_tools(declared: set[str]) -> None:
    """The run is a harness error when the CLI was not a single agent or its tools cannot be seen."""
    if not declared:
        raise RuntimeError("Gemini CLI telemetry has no tool declarations; the excluded tools cannot be checked")
    if offered := sorted(declared & set(EXCLUDED_TOOLS)):
        raise RuntimeError(f"Gemini CLI declared excluded tools to the model: {', '.join(offered)}")


def observed_sampling(telemetry_text: str) -> list[dict[str, Any]]:
    """Each distinct (model, temperature, top_p, max output tokens) the requests were sent with, and how often.

    The CLI writes the details event twice per call, on sending and on the reply (which has a response id);
    only the first is a request. The last calls of a run can be missing: the CLI may exit before flushing them.
    """
    counts: dict[tuple, int] = {}
    for attributes in _telemetry_objects(telemetry_text):
        if attributes.get("event.name") != INFERENCE_DETAILS_EVENT or "gen_ai.response.id" in attributes:
            continue
        key = tuple(attributes.get(name) for name in (
            "gen_ai.request.model", "gen_ai.request.temperature", "gen_ai.request.top_p", "gen_ai.request.max_tokens"))
        counts[key] = counts.get(key, 0) + 1
    return [
        {"model": model, "temperature": temperature, "top_p": top_p, "max_output_tokens": max_tokens, "requests": n}
        for (model, temperature, top_p, max_tokens), n in counts.items()
    ]


def keep_oracle_safe_test_edits(spec: MigrationSpec, baseline: str = "HEAD") -> list[TestEditRecord]:
    """Hold the CLI's test edits to the pipeline's rule: keep oracle-safe ones, restore the rest.

    Compared with `baseline`, the commit the run started from, so an edit the CLI committed is still seen.
    """
    target = Path(spec.target_repo_path)
    gate = TestEditGate(spec, wave=1)
    other: list[TestEditRecord] = []
    for relative in _changed_paths(target, baseline):
        if not is_test_path(Path(relative), spec.ecosystem):
            continue
        path = target / relative
        original = _git_show(target, baseline, relative)
        edited = path.read_bytes() if path.is_file() else None
        if not _is_text(original) or not _is_text(edited):
            other.append(_restore_binary(path, relative, original, edited))
            continue
        before, after = _text(original), _text(edited)
        diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), relative, relative))
        if edited is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(before, encoding="utf-8")
            other.append(TestEditRecord(wave=1, file_path=relative, verdict="rejected", reasons=["test_file_deleted"],
                                        details=[f"{relative} was deleted; restored"], diff=diff))
            continue
        if original is None:
            path.unlink()
        else:
            path.write_text(before, encoding="utf-8")
        gate.guard(path, diff, lambda path=path, after=after: _write(path, after))
    return gate.records + other


def check_test_edits(spec: MigrationSpec, baseline: str) -> str:
    """What the post-run pass would do with each changed test file, without touching any of them."""
    target = Path(spec.target_repo_path)
    gate = TestEditGate(spec, wave=1)
    lines: list[str] = []
    for relative in _changed_paths(target, baseline):
        if not is_test_path(Path(relative), spec.ecosystem):
            continue
        path = target / relative
        original, edited = _git_show(target, baseline, relative), path.read_bytes() if path.is_file() else None
        if edited is None or not _is_text(original) or not _is_text(edited):
            lines.append(f"{relative}: refused: {'deleted' if edited is None else TEST_DATA_MESSAGE}")
            continue
        diff = "".join(difflib.unified_diff(
            _text(original).splitlines(True), _text(edited).splitlines(True), relative, relative))
        result = gate.guard(path, diff, lambda path=path: PatchResult(file_path=str(path), status="applied"))
        lines.append(f"{relative}: kept" if result.status == "applied" else f"{relative}: refused: {result.error}")
    if not lines:
        return ""
    return (
        "=== test-edit check: after the run, every refused test edit is reverted ===\n"
        + "\n".join(lines) + "\n=== end of test-edit check ===\n"
    )


class TestRequestService:
    """Answers the test wrapper from inside the CLI's container: the test-edit verdicts, then the round's tests.

    The tests run here, on the host, with the pipeline's round test command, so they run in a fresh subject
    container that holds the oracle while the CLI's own container does not.
    """

    __test__ = False

    def __init__(self, spec: MigrationSpec, baseline: str, exchange: Path, *, interval_s: float = 0.5) -> None:
        self._spec, self._baseline, self._interval = spec, baseline, interval_s
        self._requests, self._responses = exchange / "requests", exchange / "responses"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        #: (started_at, whole test output) of every test run, in order.
        self.rounds: list[tuple[str, str]] = []

    def __enter__(self) -> "TestRequestService":
        self._requests.mkdir(parents=True, exist_ok=True)
        self._responses.mkdir(parents=True, exist_ok=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._thread.join(timeout=self._spec.test_timeout_s + WRAPPER_WAIT_MARGIN_S)

    def _serve(self) -> None:
        while not self._stop.wait(self._interval):
            for request in sorted(self._requests.iterdir()):
                output, exit_code = self._answer()
                (self._responses / f"{request.name}.out").write_text(output, encoding="utf-8")
                # Written last: the wrapper waits for this file.
                (self._responses / f"{request.name}.exit").write_text(str(exit_code), encoding="utf-8")
                request.unlink(missing_ok=True)

    def _answer(self) -> tuple[str, int]:
        try:
            report = check_test_edits(self._spec, self._baseline)
        except Exception as exc:  # a failed check must not stop the CLI's test run
            report = f"=== test-edit check failed: {type(exc).__name__}: {exc} ===\n"
        started_at = datetime.now(timezone.utc).isoformat()
        result = execution.run_tests(
            self._spec.round_test_command or self._spec.test_command, str(self._spec.target_repo_path),
            timeout_seconds=self._spec.test_timeout_s, truncate_tail_lines=None,
        )
        output = str(result.get("raw_output") or result.get("message") or "")
        self.rounds.append((started_at, output))
        code = int(result.get("exit_code") or 1)
        # A timed-out run reports -1, which `exit` in sh cannot take.
        return report + output, 0 if result.get("passed") else (code if 1 <= code <= 255 else 1)


class GeminiCliHarness:
    """A `RunnerSettings.pipeline` that runs Gemini CLI instead of the orchestrator."""

    def __init__(self, subject: Subject, *, model: str, max_turns: int = DEFAULT_MAX_TURNS,
                 timeout_s: int | None = None, max_output_tokens: int | None = None) -> None:
        self._subject = subject
        self._model = model
        self._max_turns = max_turns
        self._timeout_s = timeout_s or int(os.getenv("GEMINI_CLI_TIMEOUT_S", "10800"))
        self._max_output_tokens = max_output_tokens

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
        if not spec.environment_image:
            raise RuntimeError("Gemini CLI runs on the subject image; the spec names none (environment_image)")
        target = Path(spec.target_repo_path)
        baseline_sha = _git(target, "rev-parse", "HEAD").strip()
        artifacts = recorder.run_dir / "gemini_cli"
        image = self._build_image(spec.environment_image)
        metadata = {"cli_version": self._cli_version(image), "image_id": _image_id(image), "baseline_sha": baseline_sha}
        exit_code, stream, timed_out, test_edits = None, [], False, []
        service = TestRequestService(spec, baseline_sha, artifacts / "checks")
        try:
            task = render_task(spec, test_command=f"sh {TEST_WRAPPER}", baseline_output=baseline_output)
            with service:
                exit_code, stream, timed_out = self._run_cli(spec, artifacts, image, task)
        finally:
            subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
            telemetry = _read(artifacts / "telemetry.log")
            records = trace_records(stream, telemetry, _session_log(artifacts))
            for record in records:
                recorder.record({"iteration": 0, "step": None, **record})
            self._record_test_rounds(recorder, service.rounds)
            test_edits = keep_oracle_safe_test_edits(spec, baseline_sha)
            metadata.update(declared_tools=sorted(declared_tools(telemetry)), sampling=observed_sampling(telemetry),
                            policy_sha256=_sha256(artifacts / "policies" / POLICY_FILE), test_runs=len(service.rounds),
                            shell_refusals=shell_refusals(_stream_events(stream)))
            (artifacts / "harness_metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        check_declared_tools(set(metadata["declared_tools"]))
        calls = [r for r in records if r["kind"] == "llm_call"]
        return PipelineOutcome(
            outcome=self._outcome(exit_code, stream, calls, timed_out=timed_out),
            duration_seconds=time.monotonic() - started,
            test_edit_policy=spec.test_edit_policy,
            test_edits=test_edits,
            harness_metadata=metadata,
        )

    def _build_image(self, base: str) -> str:
        """The study's subject image (built by the runner) plus the pinned CLI, under the study's own tag."""
        image = f"{base}_gemini_cli"
        proc = subprocess.run(
            ["docker", "build", "--network=host", "-f", str(DOCKERFILE), "--build-arg", f"BASE={base}",
             "--build-arg", f"GEMINI_CLI_VERSION={GEMINI_CLI_VERSION}", "-t", image, str(DOCKERFILE.parent)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker build failed for the Gemini CLI image:\n{proc.stdout}\n{proc.stderr}")
        return image

    @staticmethod
    def _cli_version(image: str) -> str:
        proc = subprocess.run(["docker", "run", "--rm", "--network", "none", image, "gemini", "--version"],
                              capture_output=True, text=True)
        return proc.stdout.strip() or proc.stderr.strip()

    def _write_inputs(self, artifacts: Path, task: str) -> Path:
        """Settings, policy and task under ~/.gemini; the test wrapper in a folder mounted read-only."""
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "settings.json").write_text(json.dumps(
            settings(self._model, self._max_turns, max_output_tokens=self._max_output_tokens), indent=2), encoding="utf-8")
        (artifacts / "policies").mkdir(exist_ok=True)
        (artifacts / "policies" / POLICY_FILE).write_text(POLICY, encoding="utf-8")
        (artifacts / "task.txt").write_text(task, encoding="utf-8")
        harness = artifacts / "harness"
        harness.mkdir(exist_ok=True)
        wait_s = self._subject.build.test_timeout_s + WRAPPER_WAIT_MARGIN_S
        (harness / "run_tests.sh").write_text(test_wrapper_script(wait_s=wait_s), encoding="utf-8")
        return harness

    def _run_cli(self, spec: MigrationSpec, artifacts: Path, image: str, task: str) -> tuple[int | None, list[str], bool]:
        harness = self._write_inputs(artifacts, task)
        build = self._subject.build
        name = f"{image}-{uuid4().hex[:8]}"
        command = [
            "docker", "run", "--rm", "--name", name, "--network", build.network, "--user", f"{os.getuid()}:{os.getgid()}",
            "-e", "GEMINI_API_KEY", "-e", "GEMINI_CLI_TRUST_WORKSPACE=true",
            "-v", f"{Path(spec.target_repo_path).resolve()}:{build.workdir}", "-v", f"{artifacts.resolve()}:{GEMINI_HOME}",
            "-v", f"{harness.resolve()}:{HARNESS_DIR}:ro", "-v", f"{(artifacts / 'checks').resolve()}:{CHECKS_DIR}",
            "-w", build.workdir, image,
            "gemini", "-p", task, "-m", self._model, "--yolo", "--sandbox=false", "--output-format", "stream-json",
        ]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=self._timeout_s)
        except subprocess.TimeoutExpired:
            # Killing the docker client leaves the container running and editing the tree.
            timed_out = True
            subprocess.run(["docker", "kill", name], capture_output=True)
            stdout, stderr = process.communicate()
        (artifacts / "stream.jsonl").write_text(stdout, encoding="utf-8")
        (artifacts / "stderr.txt").write_text(stderr, encoding="utf-8")
        return (None if timed_out else process.returncode), stdout.splitlines(), timed_out

    @staticmethod
    def _record_test_rounds(recorder: TraceRecorder, rounds: list[tuple[str, str]]) -> None:
        for number, (started_at, output) in enumerate(rounds, start=1):
            recorder.write_test_round(number, output)
            recorder.record({"kind": "test_round", "iteration": 0, "started_at": started_at,
                             "output_tail": output[-1500:]})

    def _outcome(self, exit_code: int | None, stream: list[str], calls: list[dict[str, Any]], *,
                 timed_out: bool) -> MigrationOutcome:
        result = next((e for e in map(_json_or_none, reversed(stream)) if isinstance(e, dict) and e.get("type") == "result"), {})
        if not timed_out and exit_code not in (0, EXIT_TURN_LIMIT):
            # API failures and bad arguments are infrastructure: the runner labels them for a rerun.
            error = (result.get("error") or {}).get("message") or "no result event"
            raise RuntimeError(f"Gemini CLI exited {exit_code}: {error}")
        hit_cap = exit_code == EXIT_TURN_LIMIT
        if timed_out:
            reason = f"Gemini CLI ran past its {self._timeout_s}s limit and was stopped"
        else:
            reason = f"Gemini CLI turn limit ({self._max_turns}) reached" if hit_cap else None
        return MigrationOutcome(
            status="abort" if hit_cap or timed_out else "success",
            # The CLI makes no test claim; the harness's oracle run decides "tests pass".
            tests_passed=False,
            abort_reason=reason,
            wave=1, reviewer_rounds=0, fixer_iterations=0,
            llm_calls=len(calls),
            input_tokens=sum(c["tokens_in"] for c in calls),
            output_tokens=sum(c["tokens_out"] for c in calls),
            budget_exceeded="llm_calls" if hit_cap else None,
            stop_reason="cli_timeout" if timed_out else None,
            llm_calls_limit=self._max_turns, fixer_iterations_limit=0,
        )


def _json_or_none(line: str) -> Any:
    try:
        return json.loads(line)
    except (TypeError, ValueError):
        return None


def _stream_events(stream_lines: Iterable[str]) -> list[dict[str, Any]]:
    return [e for e in map(_json_or_none, stream_lines) if isinstance(e, dict)]


def _telemetry_objects(text: str, key: str = "event.name") -> list[dict[str, Any]]:
    """Every object holding `key` (log record attributes, span attributes), in file order.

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
        found.extend(_objects_with(obj, key))


def _objects_with(obj: Any, key: str) -> list[dict[str, Any]]:
    if isinstance(obj, dict):
        if key in obj:
            return [obj]
        return [found for value in obj.values() for found in _objects_with(value, key)]
    if isinstance(obj, list):
        return [found for value in obj for found in _objects_with(value, key)]
    return []


def _declaration_names(definitions: Any) -> set[str]:
    if isinstance(definitions, dict):
        names = {str(d.get("name")) for d in definitions.get("functionDeclarations") or [] if isinstance(d, dict)}
        return names | {n for value in definitions.values() if isinstance(value, (dict, list)) for n in _declaration_names(value)}
    if isinstance(definitions, list):
        return {name for value in definitions for name in _declaration_names(value)}
    return set()


def _is_main(attributes: dict[str, Any]) -> bool:
    return attributes.get("role") in (None, "main")


def _llm_call(index: int, attributes: dict[str, Any]) -> dict[str, Any]:
    tokens_in = int(attributes.get("input_token_count") or 0)
    thoughts = int(attributes.get("thoughts_token_count") or 0)
    # Thinking is billed as output; the pipeline's Gemini client counts it the same way.
    tokens_out = int(attributes.get("output_token_count") or 0) + thoughts
    record = {
        "kind": "llm_call",
        "call_id": f"{attributes.get('prompt_id') or 'call'}-{index}",
        "node": NODE,
        "role": attributes.get("role") or "main",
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


def _session_calls(session_text: str, api_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per main-agent response in the session log; a message rewritten later (its tool calls
    completed) appears again with the same id, and the last copy counts. Latency comes from the
    telemetry's main responses, in order."""
    messages: dict[str, dict[str, Any]] = {}
    for line in session_text.splitlines():
        message = _json_or_none(line)
        if isinstance(message, dict) and message.get("type") == "gemini" and message.get("id") and message.get("tokens"):
            messages[str(message["id"])] = message
    latencies = [int(a.get("duration_ms") or 0) for a in api_events
                 if _is_main(a) and a.get("event.name") == API_RESPONSE_EVENT]
    calls = []
    for index, message in enumerate(messages.values()):
        tokens = message["tokens"]
        thoughts = int(tokens.get("thoughts") or 0)
        tokens_in, tokens_out = int(tokens.get("input") or 0), int(tokens.get("output") or 0) + thoughts
        calls.append({
            "kind": "llm_call", "call_id": str(message["id"]), "node": NODE, "role": "main",
            "started_at": message.get("timestamp"),
            "latency_ms": latencies[index] if index < len(latencies) else None,
            "ok": True, "served_model": message.get("model"),
            "tokens_in": tokens_in, "tokens_out": tokens_out, "tokens_cached": int(tokens.get("cached") or 0),
            "tokens_reasoning": thoughts, "tokens_total": tokens_in + tokens_out,
        })
    return calls


def _session_log(artifacts: Path) -> str:
    """The session logs the CLI wrote under ~/.gemini/tmp/<project>/chats/, concatenated."""
    return "\n".join(_read(path) for path in sorted(artifacts.glob("tmp/*/chats/session-*.jsonl")))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _image_id(image: str) -> str:
    return subprocess.run(["docker", "image", "inspect", "-f", "{{.Id}}", image], capture_output=True, text=True).stdout.strip()


def _aggregate_call(result: dict[str, Any]) -> dict[str, Any]:
    stats = result.get("stats") or {}
    tokens_in, tokens_out = int(stats.get("input_tokens") or 0), int(stats.get("output_tokens") or 0)
    return {
        "kind": "llm_call", "call_id": "gemini-cli-total", "node": NODE, "role": "main",
        "started_at": result.get("timestamp"),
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
        "kind": "llm_call", "call_id": "gemini-cli-unlogged", "node": NODE, "role": "main",
        "started_at": result.get("timestamp"),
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


def _changed_paths(target: Path, baseline: str) -> list[str]:
    """Files that differ from `baseline` (committed or not), plus untracked ones."""
    tracked = _git(target, "diff", "--name-only", "--no-renames", baseline).splitlines()
    untracked = _git(target, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted({p for p in tracked + untracked if p})


def _git_show(target: Path, baseline: str, relative: str) -> bytes | None:
    proc = subprocess.run(["git", "show", f"{baseline}:{relative}"], cwd=target, capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def _is_text(content: bytes | None) -> bool:
    if content is None:
        return True
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _text(content: bytes | None) -> str:
    return content.decode("utf-8") if content is not None else ""


def _restore_binary(path: Path, relative: str, original: bytes | None, edited: bytes | None) -> TestEditRecord:
    """A binary test file is test data: compared as bytes, and any change undone."""
    if original is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(original)
    return TestEditRecord(wave=1, file_path=relative, verdict="rejected", reasons=["test_data"],
                          details=[f"{relative}: {TEST_DATA_MESSAGE}"], diff=f"Binary file {relative} changed")


def _git(target: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=target, check=True, capture_output=True, text=True).stdout


def _write(path: Path, content: str) -> PatchResult:
    path.write_text(content, encoding="utf-8")
    return PatchResult(file_path=str(path), status="applied")
