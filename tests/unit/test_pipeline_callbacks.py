"""What the run log records about each chat-model reply."""

from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from utils.pipeline_callbacks import PipelineEventCallbackHandler


def _llm_end_line(monkeypatch, message: AIMessage) -> str:
    lines: list[str] = []
    monkeypatch.setattr("utils.pipeline_callbacks.write", lines.append)
    PipelineEventCallbackHandler().on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=uuid4()
    )
    return lines[-1]


def test_llm_end_shows_a_length_cut_reply_that_returned_nothing_usable(monkeypatch):
    """DeepSeek spent 131,072 tokens on turns that came back empty; the log must say how."""
    message = AIMessage(
        content="",
        invalid_tool_calls=[{"name": "run_fixer", "args": '{"orchestrator_instructions": "Goal', "id": "c1", "error": None}],
        response_metadata={"finish_reason": "length"},
    )

    line = _llm_end_line(monkeypatch, message)

    assert "finish=length content_chars=0 tool_calls=0 invalid_tool_calls=1" in line


def test_llm_end_reads_ollamas_done_reason_and_counts_text_and_tool_calls(monkeypatch):
    message = AIMessage(
        content=[{"type": "text", "text": "abc"}],
        tool_calls=[{"name": "run_fixer", "args": {}, "id": "c1"}],
        response_metadata={"done_reason": "stop"},
    )

    line = _llm_end_line(monkeypatch, message)

    assert "finish=stop content_chars=3 tool_calls=1 invalid_tool_calls=0" in line


def test_llm_end_names_the_tools_a_reply_called(monkeypatch):
    """A call to a tool the agent lacks is answered by the tool node without a TOOL CALL line."""
    message = AIMessage(
        content="",
        tool_calls=[
            {"name": "read_file", "args": {}, "id": "c1"},
            {"name": "repo_browser.search", "args": {}, "id": "c2"},
        ],
        response_metadata={"done_reason": "stop"},
    )

    line = _llm_end_line(monkeypatch, message)

    assert line.endswith("tool_calls=2 invalid_tool_calls=0 called=[read_file, repo_browser.search]")


def test_llm_end_takes_token_counts_from_the_reply_when_the_client_reports_none(monkeypatch):
    """The Gemini client leaves `llm_output` empty; its counts are on the message."""
    message = AIMessage(
        content="",
        tool_calls=[{"name": "run_fixer", "args": {}, "id": "c1"}],
        usage_metadata={"input_tokens": 9737, "output_tokens": 346, "total_tokens": 10083},
        response_metadata={"finish_reason": "STOP"},
    )

    line = _llm_end_line(monkeypatch, message)

    assert '"input_tokens": 9737' in line and '"output_tokens": 346' in line
    assert "tokens=<none>" not in line


def test_pipelines_started_in_the_same_second_get_their_own_log(tmp_path):
    """Two benchmark runs in parallel opened the same run_<second>.log and overwrote each other."""
    from utils import event_logger

    first = event_logger.configure_log_file(str(tmp_path))
    event_logger.write("first pipeline")
    event_logger.close_log_file()
    second = event_logger.configure_log_file(str(tmp_path))
    event_logger.write("second pipeline")
    event_logger.close_log_file()

    assert first != second
    assert first.read_text() == "first pipeline\n" and second.read_text() == "second pipeline\n"
    assert sorted(p.name for p in tmp_path.glob("run_*.log")) == [first.name, second.name]
