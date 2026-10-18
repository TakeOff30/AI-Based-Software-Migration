"""Gemini CLI as the single-agent arm: what it is told, how its calls are traced, which test edits it keeps."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from evaluation.case_study.gemini_cli import keep_oracle_safe_test_edits, render_task, trace_records
from models import SBOMDiff
from tests.conftest import minimal_migration_spec

ORIGINAL_TEST = (
    "from myapp import client\n\n"
    "def test_reply():\n"
    "    r = client.complete('hi')\n"
    "    assert r == 'hello'\n"
)
HARNESS_EDIT = ORIGINAL_TEST.replace("from myapp import client", "from myapp import new_client as client")
ORACLE_EDIT = ORIGINAL_TEST.replace("== 'hello'", "== 'bye'")


def _api_response(prompt_id: str, tokens_in: int, tokens_out: int, thoughts: int, cached: int) -> dict:
    return {
        "body": "API response",
        "attributes": {
            "event.name": "gemini_cli.api_response",
            "event.timestamp": "2026-10-11T10:00:00.000Z",
            "model": "gemini-3.8-flash",
            "duration_ms": 1500,
            "prompt_id": prompt_id,
            "input_token_count": tokens_in,
            "output_token_count": tokens_out,
            "thoughts_token_count": thoughts,
            "cached_content_token_count": cached,
            "total_token_count": tokens_in + tokens_out + thoughts,
        },
    }


STREAM = [
    {"type": "init", "timestamp": "2026-10-11T10:00:00.000Z", "session_id": "s", "model": "gemini-3.8-flash"},
    {"type": "tool_use", "timestamp": "2026-10-11T10:00:01.000Z", "tool_name": "read_file", "tool_id": "t1",
     "parameters": {"file_path": "app.py"}},
    {"type": "tool_result", "timestamp": "2026-10-11T10:00:01.250Z", "tool_id": "t1", "status": "success",
     "output": "a = 1\n"},
    {"type": "result", "timestamp": "2026-10-11T10:00:05.000Z", "status": "success",
     "stats": {"total_tokens": 1400, "input_tokens": 1200, "output_tokens": 200, "cached": 300, "input": 900,
               "duration_ms": 5000, "tool_calls": 1, "models": {}}},
]


def test_each_model_call_in_the_telemetry_becomes_one_llm_call_record():
    # The telemetry exporter writes pretty-printed JSON objects back to back, not one per line.
    telemetry = "\n".join(json.dumps(r, indent=2) for r in (_api_response("p#1", 1000, 50, 30, 200),
                                                            _api_response("p#2", 1100, 70, 0, 900)))

    records = trace_records([json.dumps(e) for e in STREAM], telemetry)

    calls = [r for r in records if r["kind"] == "llm_call"]
    assert [(c["tokens_in"], c["tokens_out"], c["tokens_reasoning"], c["tokens_cached"]) for c in calls] == [
        (1000, 80, 30, 200), (1100, 70, 0, 900)]  # thinking billed as output, as the pipeline's Gemini client counts it
    assert {c["node"] for c in calls} == {"gemini-cli"} and calls[0]["served_model"] == "gemini-3.8-flash"
    [tool] = [r for r in records if r["kind"] == "tool_call"]
    assert tool["tool_name"] == "read_file" and tool["ok"] is True and tool["latency_ms"] == 250


def test_without_telemetry_the_run_totals_become_one_record():
    records = trace_records([json.dumps(e) for e in STREAM], "")

    [call] = [r for r in records if r["kind"] == "llm_call"]
    assert (call["tokens_in"], call["tokens_out"], call["tokens_cached"]) == (1200, 200, 300)
    assert call["aggregate"] is True


def test_the_task_states_the_migration_and_the_test_rule_but_nothing_the_pipeline_computes(tmp_path: Path):
    spec = minimal_migration_spec(source_repo_path=tmp_path, target_repo_path=tmp_path).model_copy(update={
        "migration_type": "substitution",
        "source_libraries": ["litellm"],
        "target_libraries": ["openai", "anthropic"],
        "sbom_diff": SBOMDiff(added={"anthropic": "1.11.0"}, removed={"litellm": "1.82.6"}),
        "scan_paths": ["nanobot"],
        "test_edit_policy": "harness_only",
    })

    task = render_task(spec, test_command="sh /opt/case_study/run_tests.sh", baseline_output="E   ModuleNotFoundError: No module named 'litellm'")

    assert "Replace litellm with openai, anthropic" in task
    assert "sh /opt/case_study/run_tests.sh" in task and "No module named 'litellm'" in task
    assert "nanobot" in task and "keep every test name, assert" in task
    assert "manifest" not in task.lower() and "occurrence" not in task.lower()


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        (root / "tests").mkdir(parents=True)
        (root / "app.py").write_text("a = 1\n")
        for name in ("test_harness.py", "test_oracle.py", "test_deleted.py"):
            (root / "tests" / name).write_text(ORIGINAL_TEST)
    git = ["git", "-c", "user.email=a@b", "-c", "user.name=a"]
    subprocess.run(["git", "init", "-q"], cwd=target, check=True)
    subprocess.run([*git, "add", "-A"], cwd=target, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "baseline"], cwd=target, check=True)
    return source, target


def test_test_edits_follow_the_same_rule_as_the_pipeline(repos: tuple[Path, Path]):
    source, target = repos
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(
        update={"test_edit_policy": "harness_only"})
    (target / "tests" / "test_harness.py").write_text(HARNESS_EDIT)
    (target / "tests" / "test_oracle.py").write_text(ORACLE_EDIT)
    (target / "tests" / "test_deleted.py").unlink()
    (target / "app.py").write_text("a = 2\n")

    records = keep_oracle_safe_test_edits(spec)

    assert (target / "tests" / "test_harness.py").read_text() == HARNESS_EDIT
    assert (target / "tests" / "test_oracle.py").read_text() == ORIGINAL_TEST
    assert (target / "tests" / "test_deleted.py").read_text() == ORIGINAL_TEST
    assert (target / "app.py").read_text() == "a = 2\n"
    verdicts = {r.file_path: r.verdict for r in records}
    assert verdicts == {"tests/test_harness.py": "accepted", "tests/test_oracle.py": "rejected",
                        "tests/test_deleted.py": "rejected"}


def test_under_forbid_every_test_edit_is_undone(repos: tuple[Path, Path]):
    source, target = repos
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target)
    (target / "tests" / "test_harness.py").write_text(HARNESS_EDIT)

    records = keep_oracle_safe_test_edits(spec)

    assert (target / "tests" / "test_harness.py").read_text() == ORIGINAL_TEST
    assert [r.verdict for r in records] == ["forbidden"]


def test_a_gemini_md_anywhere_in_the_target_is_found_before_the_cli_starts(tmp_path: Path):
    """Smoke run S2: Gemini CLI 0.63.0 loaded a root GEMINI.md although context.fileName named
    another file; the setting only adds names, so the subject must not contain one."""
    from evaluation.case_study.gemini_cli import auto_loaded_instruction_files

    (tmp_path / "pkg" / "docs").mkdir(parents=True)
    (tmp_path / "pkg" / "docs" / "GEMINI.md").write_text("do X")
    (tmp_path / "AGENTS.md").write_text("not loaded by Gemini CLI")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "GEMINI.md").write_text("ignored")

    assert auto_loaded_instruction_files(tmp_path) == ["pkg/docs/GEMINI.md"]


def test_tokens_the_cli_counted_but_never_logged_are_added_as_one_record():
    """Smoke run S2: the result event counted 175,296 input tokens, the telemetry file 153,474 —
    the call cut off by the turn cap was never written before the CLI exited."""
    telemetry = json.dumps(_api_response("p#1", 1000, 50, 30, 200))  # STREAM's result says 1200 in, 200 out, 300 cached

    records = trace_records([json.dumps(e) for e in STREAM], telemetry)

    calls = [r for r in records if r["kind"] == "llm_call"]
    [unlogged] = [c for c in calls if c.get("unlogged")]
    assert (unlogged["tokens_in"], unlogged["tokens_out"], unlogged["tokens_cached"]) == (200, 150, 100)
    assert sum(c["tokens_in"] for c in calls) == 1200


def test_the_settings_make_one_agent_with_the_pipelines_sampling():
    from evaluation.case_study.gemini_cli import EXCLUDED_TOOLS, settings

    found = settings("gemini-3.8-flash", 500, max_output_tokens=32768)

    assert set(found["tools"]["exclude"]) == set(EXCLUDED_TOOLS) == {"invoke_agent", "activate_skill", "enter_plan_mode"}
    [override] = found["modelConfigs"]["customOverrides"]
    assert override["match"] == {"model": "gemini-3.8-flash"}
    assert override["modelConfig"]["generateContentConfig"] == {"temperature": 0, "maxOutputTokens": 32768}
    assert found["security"]["environmentVariableRedaction"]["enabled"] is True


def _span(tools: list[str]) -> dict:
    definitions = [{"functionDeclarations": [{"name": name, "description": "d"} for name in tools]}]
    return {"name": "llm_call", "attributes": {"gen_ai.tool.definitions": json.dumps(definitions)}}


def test_the_declared_tools_are_read_from_the_telemetry_and_checked():
    from evaluation.case_study.gemini_cli import check_declared_tools, declared_tools

    telemetry = json.dumps(_span(["read_file", "run_shell_command"]), indent=2) + "\n" + json.dumps(
        _span(["read_file", "google_web_search"]), indent=2)

    assert declared_tools(telemetry) == {"read_file", "run_shell_command", "google_web_search"}
    check_declared_tools({"read_file"})
    with pytest.raises(RuntimeError, match="invoke_agent"):
        check_declared_tools({"read_file", "invoke_agent"})
    with pytest.raises(RuntimeError, match="no tool declarations"):
        check_declared_tools(set())


def test_the_sampling_each_request_used_is_read_from_the_telemetry():
    from evaluation.case_study.gemini_cli import observed_sampling

    details = {"attributes": {"event.name": "gen_ai.client.inference.operation.details", "gen_ai.request.model": "gemini-3.8-flash",
                              "gen_ai.request.temperature": 0, "gen_ai.request.top_p": 0.95, "gen_ai.request.max_tokens": 32768}}
    reply = {"attributes": {**details["attributes"], "gen_ai.response.id": "r1", "gen_ai.usage.output_tokens": 9}}
    # One details event on sending and one on the reply, per call: the replies are not requests.
    telemetry = "\n".join(json.dumps(event) for _ in range(3) for event in (details, reply))

    assert observed_sampling(telemetry) == [
        {"model": "gemini-3.8-flash", "temperature": 0, "top_p": 0.95, "max_output_tokens": 32768, "requests": 3}]


def _session_line(message_id: str, tokens: dict, model: str = "gemini-3.8-flash", tool_calls: int = 0) -> str:
    return json.dumps({"id": message_id, "timestamp": "2026-10-17T10:00:00.000Z", "type": "gemini", "content": "",
                       "model": model, "tokens": tokens, "toolCalls": [{"id": f"t{i}"} for i in range(tool_calls)]})


def _api(role: str, model: str, duration: int, name: str = "gemini_cli.api_response", **tokens) -> dict:
    return {"attributes": {"event.name": name, "role": role, "model": model, "duration_ms": duration,
                           "event.timestamp": "2026-10-17T10:00:00.000Z", **tokens}}


def test_llm_calls_come_from_the_session_log_deduplicated_with_latency_from_telemetry():
    from evaluation.case_study.gemini_cli import trace_records

    first = {"input": 1000, "output": 40, "cached": 100, "thoughts": 60, "tool": 0, "total": 1100}
    session = "\n".join([
        json.dumps({"sessionId": "s", "startTime": "2026-10-17T10:00:00.000Z"}),
        json.dumps({"id": "u1", "type": "user", "content": "task"}),
        _session_line("g1", first),
        json.dumps({"$set": {"lastUpdated": "x"}}),
        _session_line("g1", first, tool_calls=1),
        _session_line("g2", {"input": 2000, "output": 10, "cached": 0, "thoughts": 0, "tool": 0, "total": 2010}),
    ])
    telemetry = "\n".join(json.dumps(r) for r in (
        _api("main", "gemini-3.8-flash", 1500), _api("utility_loop_detector", "gemini-3-flash-preview", 300,
                                                     input_token_count=500, output_token_count=5),
        _api("main", "gemini-3.8-flash", 2500)))

    calls = [r for r in trace_records([], telemetry, session) if r["kind"] == "llm_call"]

    main = [c for c in calls if c["role"] == "main"]
    assert [(c["tokens_in"], c["tokens_out"], c["tokens_reasoning"], c["latency_ms"]) for c in main] == [
        (1000, 100, 60, 1500), (2000, 10, 0, 2500)]
    [helper] = [c for c in calls if c["role"] != "main"]
    assert helper["role"] == "utility_loop_detector" and helper["served_model"] == "gemini-3-flash-preview"
    assert helper["tokens_in"] == 500


def _request(exchange: Path, request_id: str) -> tuple[str, str]:
    """What the wrapper does inside the container: drop a request, wait for the output and the exit code."""
    import time

    (exchange / "requests" / request_id).touch()
    for _ in range(100):
        if (exchange / "responses" / f"{request_id}.exit").is_file():
            return ((exchange / "responses" / f"{request_id}.out").read_text(),
                    (exchange / "responses" / f"{request_id}.exit").read_text().strip())
        time.sleep(0.05)
    raise AssertionError("no response")


def test_the_cli_tests_run_on_the_host_with_the_pipelines_round_command(repos: tuple[Path, Path], tmp_path: Path):
    from evaluation.case_study.gemini_cli import TestRequestService

    source, target = repos
    baseline = subprocess.run(["git", "rev-parse", "HEAD"], cwd=target, capture_output=True, text=True).stdout.strip()
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(update={
        "test_edit_policy": "harness_only",
        "test_command": "echo whole-suite",
        "round_test_command": "echo round-suite; echo '1 failed, 3 passed in 1s'; exit 1",
    })
    (target / "tests" / "test_oracle.py").write_text(ORACLE_EDIT)

    with TestRequestService(spec, baseline, tmp_path / "exchange", interval_s=0.01) as service:
        output, exit_code = _request(tmp_path / "exchange", "r1")

    assert "tests/test_oracle.py: refused" in output and "round-suite" in output and "whole-suite" not in output
    assert exit_code == "1"
    [(started_at, recorded)] = service.rounds
    assert started_at and "1 failed, 3 passed" in recorded and "test-edit check" not in recorded


def test_the_cli_image_holds_no_oracle_and_the_wrapper_runs_no_test_itself():
    from evaluation.case_study.gemini_cli import DOCKERFILE, test_wrapper_script

    assert "rm -rf /opt/case_study/oracle" in DOCKERFILE.read_text()
    wrapper = test_wrapper_script(wait_s=1020)
    assert "run_tests.sh" not in wrapper and "pytest" not in wrapper and "exit $(cat" in wrapper


def test_shell_commands_the_cli_refused_are_counted():
    from evaluation.case_study.gemini_cli import shell_refusals

    events = [
        {"type": "tool_use", "tool_name": "run_shell_command", "tool_id": "a", "parameters": {"command": "seq 100 | tail -n 50"}},
        {"type": "tool_result", "tool_id": "a", "status": "error",
         "error": {"type": "policy", "message": "Tool execution denied by policy."}},
        {"type": "tool_use", "tool_name": "run_shell_command", "tool_id": "b", "parameters": {"command": "echo $(id)"}},
        {"type": "tool_result", "tool_id": "b", "status": "error",
         "error": {"message": "Command injection detected: command substitution syntax ($(), backticks, <() or >()) found"}},
        {"type": "tool_use", "tool_name": "run_shell_command", "tool_id": "c", "parameters": {"command": "false"}},
        {"type": "tool_result", "tool_id": "c", "status": "error", "error": {"message": "Exit code 1"}},
    ]

    assert shell_refusals(events) == {
        "count": 2, "denied_by_policy": 1, "command_substitution": 1,
        "commands": ["seq 100 | tail -n 50", "echo $(id)"],
    }


def test_a_changed_binary_test_file_is_compared_as_bytes_and_restored(repos: tuple[Path, Path]):
    source, target = repos
    for root in (source, target):
        (root / "tests" / "data.bin").write_bytes(b"\x89PNG\x00\xff")
    git = ["git", "-c", "user.email=a@b", "-c", "user.name=a"]
    subprocess.run([*git, "add", "-A"], cwd=target, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "data"], cwd=target, check=True)
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(
        update={"test_edit_policy": "harness_only"})
    (target / "tests" / "data.bin").write_bytes(b"\x89PNG\x00\x00")

    records = keep_oracle_safe_test_edits(spec)

    assert (target / "tests" / "data.bin").read_bytes() == b"\x89PNG\x00\xff"
    assert [(r.file_path, r.verdict) for r in records] == [("tests/data.bin", "rejected")]


def test_edits_hidden_by_a_commit_of_the_cli_are_still_checked_against_the_baseline(repos: tuple[Path, Path]):
    source, target = repos
    baseline = subprocess.run(["git", "rev-parse", "HEAD"], cwd=target, capture_output=True, text=True).stdout.strip()
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(
        update={"test_edit_policy": "harness_only"})
    (target / "tests" / "test_oracle.py").write_text(ORACLE_EDIT)
    git = ["git", "-c", "user.email=a@b", "-c", "user.name=a"]
    subprocess.run([*git, "commit", "-qam", "agent"], cwd=target, check=True)

    keep_oracle_safe_test_edits(spec, baseline)

    assert (target / "tests" / "test_oracle.py").read_text() == ORIGINAL_TEST


def test_the_in_run_check_names_the_test_edits_the_rule_refuses_without_touching_them(repos: tuple[Path, Path]):
    from evaluation.case_study.gemini_cli import check_test_edits

    source, target = repos
    baseline = subprocess.run(["git", "rev-parse", "HEAD"], cwd=target, capture_output=True, text=True).stdout.strip()
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(
        update={"test_edit_policy": "harness_only"})
    (target / "tests" / "test_harness.py").write_text(HARNESS_EDIT)
    (target / "tests" / "test_oracle.py").write_text(ORACLE_EDIT)

    report = check_test_edits(spec, baseline)

    assert "tests/test_oracle.py: refused" in report and "tests/test_harness.py: kept" in report
    assert (target / "tests" / "test_oracle.py").read_text() == ORACLE_EDIT
