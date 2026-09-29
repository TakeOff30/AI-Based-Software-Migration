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
