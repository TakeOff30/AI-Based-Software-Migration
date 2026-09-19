"""The trace handler attributes calls to graph nodes and captures token usage."""

from pathlib import Path
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from evaluation.case_study.trace import TraceCallbackHandler, TraceRecorder


def _llm_result(tokens_in=100, tokens_out=20, cached=40, reasoning=5, model="m-2026-01") -> LLMResult:
    message = AIMessage(
        content="patched",
        usage_metadata={
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
            "input_token_details": {"cache_read": cached},
            "output_token_details": {"reasoning": reasoning},
        },
        response_metadata={"model_name": model},
    )
    return LLMResult(generations=[[ChatGeneration(message=message)]])


def _handler(tmp_path: Path) -> tuple[TraceCallbackHandler, TraceRecorder]:
    recorder = TraceRecorder(tmp_path / "run", run_id="r1")
    return TraceCallbackHandler(recorder), recorder


def test_llm_call_inside_a_nested_agent_is_attributed_to_the_outer_node(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)
    graph, node, inner_graph, inner_node, llm = (uuid4() for _ in range(5))

    handler.on_chain_start({}, {}, run_id=graph, parent_run_id=None, name="LangGraph")
    handler.on_chain_start({}, {}, run_id=node, parent_run_id=graph, name="migrate_code",
                           metadata={"langgraph_node": "migrate_code", "langgraph_step": 3})
    handler.on_chain_start({}, {}, run_id=inner_graph, parent_run_id=node, name="LangGraph")
    handler.on_chain_start({}, {}, run_id=inner_node, parent_run_id=inner_graph, name="model",
                           metadata={"langgraph_node": "model", "langgraph_step": 1})
    handler.on_chat_model_start({}, [[HumanMessage(content="key=secret123 migrate this")]],
                                run_id=llm, parent_run_id=inner_node, metadata={"langgraph_node": "model"})
    handler.on_llm_end(_llm_result(), run_id=llm)
    handler.on_chain_end({}, run_id=node)

    records = recorder.records()
    llm_calls = [r for r in records if r["kind"] == "llm_call"]
    spans = [r for r in records if r["kind"] == "node_span"]

    assert len(llm_calls) == 1
    call = llm_calls[0]
    assert call["node"] == "migrate_code"
    assert call["iteration"] == 1
    assert call["served_model"] == "m-2026-01"
    assert (call["tokens_in"], call["tokens_out"], call["tokens_cached"], call["tokens_reasoning"]) == (100, 20, 40, 5)
    assert call["run_id"] == "r1" and call["ok"] is True and call["latency_ms"] >= 0
    assert spans == [spans[0]] and spans[0]["node"] == "migrate_code" and spans[0]["step"] == 3

    message_file = tmp_path / "run" / "messages" / f"{llm}.json"
    text = message_file.read_text()
    assert "secret123" not in text and "<redacted>" in text and "patched" in text


def test_iteration_counts_each_migrate_code_span(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)
    graph = uuid4()
    handler.on_chain_start({}, {}, run_id=graph, parent_run_id=None, name="LangGraph")

    for expected in (0, 1, 2):
        node = uuid4()
        name = "retrieve_code" if expected == 0 else "migrate_code"
        handler.on_chain_start({}, {}, run_id=node, parent_run_id=graph, name=name, metadata={"langgraph_node": name})
        tool = uuid4()
        handler.on_tool_start({"name": "read_file"}, "path", run_id=tool, parent_run_id=node, name="read_file")
        handler.on_tool_end("content", run_id=tool)
        handler.on_chain_end({}, run_id=node)

    tools = [r for r in recorder.records() if r["kind"] == "tool_call"]
    assert [t["iteration"] for t in tools] == [0, 1, 2]
    assert tools[0]["tool_name"] == "read_file" and tools[0]["output_chars"] == 7


def test_errors_are_recorded_not_raised(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)
    llm, tool = uuid4(), uuid4()
    handler.on_chat_model_start({}, [[HumanMessage(content="x")]], run_id=llm, parent_run_id=None)
    handler.on_llm_error(TimeoutError("slow"), run_id=llm)
    handler.on_tool_start({}, "q", run_id=tool, parent_run_id=None, name="web_search")
    handler.on_tool_error(RuntimeError("down"), run_id=tool)

    records = recorder.records()
    assert [r["ok"] for r in records] == [False, False]
    assert records[0]["error"].startswith("TimeoutError") and records[0]["tokens_total"] == 0
    assert records[1]["tool_name"] == "web_search"
