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
