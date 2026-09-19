"""Tool and model calls are logged as they happen, so a killed run still leaves a trace."""

from uuid import uuid4

from utils import live_callback


def test_tool_and_llm_events_are_written_live(monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(live_callback, "write", lines.append)
    handler = live_callback.LiveAgentCallback("code_migrator_agent")
    run_id = uuid4()

    handler.on_tool_start({"name": "read_file"}, '{"file_path": "/repo/app.py"}', run_id=run_id)
    handler.on_tool_end('{"status": "success"}', run_id=run_id)
    handler.on_llm_start({}, ["prompt"], run_id=run_id)
    handler.on_llm_end(None, run_id=run_id)

    assert lines[0].startswith("  [code_migrator_agent] LIVE tool_start read_file(")
    assert "/repo/app.py" in lines[0]
    assert lines[1].startswith("  [code_migrator_agent] LIVE tool_end read_file")
    assert "elapsed=" in lines[1]
    assert lines[2].startswith("  [code_migrator_agent] LIVE llm_start #1")
    assert lines[3].startswith("  [code_migrator_agent] LIVE llm_end #1") and "elapsed=" in lines[3]


def test_long_tool_input_is_truncated(monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(live_callback, "write", lines.append)
    handler = live_callback.LiveAgentCallback("a")

    handler.on_tool_start({"name": "compute_diff"}, "x" * 5000, run_id=uuid4())

    assert len(lines[0]) < 400
