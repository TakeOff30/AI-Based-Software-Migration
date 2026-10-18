"""The trace handler attributes calls to the agent that made them and captures token usage."""

from pathlib import Path
from uuid import uuid4

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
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


def test_llm_call_is_attributed_to_its_agent_and_fixer_round(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)
    graph, node, fixer_tool, llm = (uuid4() for _ in range(4))

    handler.on_chain_start({}, {}, run_id=graph, parent_run_id=None, name="LangGraph")
    handler.on_chain_start({}, {}, run_id=node, parent_run_id=graph, name="deep_orchestrator",
                           metadata={"langgraph_node": "deep_orchestrator", "langgraph_step": 2})
    handler.on_tool_start({"name": "run_fixer"}, "{}", run_id=fixer_tool, parent_run_id=None, name="run_fixer",
                          metadata={"lc_agent_name": "migration_orchestrator"})
    # The orchestrator passes its callbacks explicitly, so a subagent run starts a new root.
    handler.on_chat_model_start({}, [[HumanMessage(content="key=secret123 migrate this")]],
                                run_id=llm, parent_run_id=None, metadata={"lc_agent_name": "fixer-agent"})
    handler.on_llm_end(_llm_result(), run_id=llm)
    handler.on_tool_end("{}", run_id=fixer_tool)
    handler.on_chain_end({}, run_id=node)

    records = recorder.records()
    call = next(r for r in records if r["kind"] == "llm_call")
    tool = next(r for r in records if r["kind"] == "tool_call")
    spans = [r for r in records if r["kind"] == "node_span"]

    assert (call["node"], call["iteration"]) == ("fixer-agent", 1)
    assert (tool["node"], tool["tool_name"], tool["iteration"]) == ("migration_orchestrator", "run_fixer", 1)
    assert call["served_model"] == "m-2026-01"
    assert (call["tokens_in"], call["tokens_out"], call["tokens_cached"], call["tokens_reasoning"]) == (100, 20, 40, 5)
    assert call["run_id"] == "r1" and call["ok"] is True and call["latency_ms"] >= 0
    assert len(spans) == 1 and spans[0]["node"] == "deep_orchestrator" and spans[0]["step"] == 2

    text = (tmp_path / "run" / "messages" / f"{llm}.json").read_text()
    assert "secret123" not in text and "<redacted>" in text and "patched" in text


def test_iteration_counts_each_run_fixer_call(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)

    for name in ("run_code_reviewer", "run_fixer", "run_patch_reviewer", "run_fixer"):
        tool = uuid4()
        handler.on_tool_start({"name": name}, "{}", run_id=tool, parent_run_id=None, name=name)
        handler.on_tool_end("content", run_id=tool)

    tools = [r for r in recorder.records() if r["kind"] == "tool_call"]
    assert [t["iteration"] for t in tools] == [0, 1, 1, 2]
    assert tools[0]["output_chars"] == 7


def test_patch_reviewer_test_results_become_test_round_records(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)
    fixer, reviewer = uuid4(), uuid4()
    handler.on_tool_start({"name": "run_fixer"}, "{}", run_id=fixer, parent_run_id=None, name="run_fixer")
    handler.on_tool_end("{}", run_id=fixer)
    payload = {"batch_decision": "approve", "validation": {
        "tests_ran": True, "passed": False, "total_tests": 10, "failed_tests": ["t::a", "t::b"],
        "summary": "2 failed, 8 passed", "output_tail": "FAILED t::a\nFAILED t::b"}}
    handler.on_tool_start({"name": "run_patch_reviewer"}, "{}", run_id=reviewer, parent_run_id=None,
                          name="run_patch_reviewer")
    handler.on_tool_end(ToolMessage(content=json.dumps(payload), tool_call_id="c1"), run_id=reviewer)

    rounds = [r for r in recorder.records() if r["kind"] == "test_round"]
    assert len(rounds) == 1
    assert rounds[0]["iteration"] == 1 and rounds[0]["passed"] is False
    assert rounds[0]["failed_tests"] == ["t::a", "t::b"] and rounds[0]["total_tests"] == 10
    assert "FAILED t::b" in rounds[0]["output_tail"]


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


def test_redacted_message_files_stay_valid_json(tmp_path: Path) -> None:
    """Redacting the serialized text let `key=` eat the escaped quote that closes a string."""
    import json

    from evaluation.case_study.trace import TraceRecorder

    recorder = TraceRecorder(tmp_path / "run", run_id="r1")
    code = 'OAuth1(\n    resource_owner_key=self.access_token,\n)"quoted"'
    recorder.write_messages("c1", {"prompt": [{"content": code}], "headers": "Bearer abc.def"})

    saved = json.loads((tmp_path / "run" / "messages" / "c1.json").read_text())
    assert saved["prompt"][0]["content"].startswith("OAuth1(\n    resource_owner_key=<redacted>")
    assert saved["headers"] == "Bearer <redacted>"


def test_the_models_reasoning_is_saved_with_its_answer(tmp_path: Path) -> None:
    import json

    handler, _ = _handler(tmp_path)
    llm = uuid4()
    result = _llm_result()
    result.generations[0][0].message.additional_kwargs["reasoning_content"] = "check the import first"
    handler.on_chat_model_start({}, [[HumanMessage(content="go")]], run_id=llm, parent_run_id=None,
                                metadata={"lc_agent_name": "fixer-agent"})
    handler.on_llm_end(result, run_id=llm)

    saved = json.loads((tmp_path / "run" / "messages" / f"{llm}.json").read_text())
    assert saved["reasoning"] == "check the import first"


def test_each_test_round_file_holds_the_full_output_the_pipeline_reported(tmp_path: Path) -> None:
    """The tool result carries 1,500 characters; the pipeline sends the full run as an event."""
    from utils.pipeline_callbacks import TEST_RUN_EVENT

    handler, _ = _handler(tmp_path)
    reviewer = uuid4()
    full = "E   TypeError: Invalid \"auth\" argument\n" + "x\n" * 5000 + "25 failed"
    payload = {"validation": {"tests_ran": True, "passed": False, "output_tail": "25 failed"}}
    handler.on_tool_start({"name": "run_patch_reviewer"}, "{}", run_id=reviewer, parent_run_id=None,
                          name="run_patch_reviewer")
    handler.on_custom_event(TEST_RUN_EVENT, {"raw_output": full}, run_id=uuid4())
    handler.on_tool_end(ToolMessage(content=json.dumps(payload), tool_call_id="c1"), run_id=reviewer)

    assert (tmp_path / "run" / "test_round1.txt").read_text() == full


def test_saved_prompts_keep_the_tool_call_links(tmp_path: Path) -> None:
    """A saved conversation must replay: an AI turn keeps its tool calls, a tool result its call id."""
    import json

    handler, _ = _handler(tmp_path)
    llm = uuid4()
    call = {"name": "web_search", "args": {"query": "httpx auth"}, "id": "c1", "type": "tool_call"}
    history = [HumanMessage(content="go"), AIMessage(content="", tool_calls=[call]),
               ToolMessage(content="{}", tool_call_id="c1", name="web_search")]
    handler.on_chat_model_start({}, [history], run_id=llm, parent_run_id=None, metadata={"lc_agent_name": "web-search-agent"})
    handler.on_llm_end(_llm_result(), run_id=llm)

    prompt = json.loads((tmp_path / "run" / "messages" / f"{llm}.json").read_text())["prompt"]
    assert prompt[1]["tool_calls"][0]["id"] == "c1" and prompt[1]["tool_calls"][0]["args"] == {"query": "httpx auth"}
    assert prompt[2]["tool_call_id"] == "c1" and prompt[2]["name"] == "web_search"


def test_a_tool_that_returns_an_error_is_traced_as_not_ok(tmp_path: Path) -> None:
    handler, recorder = _handler(tmp_path)
    failing, working = uuid4(), uuid4()

    handler.on_tool_start({"name": "grep_pattern"}, "{}", run_id=failing, parent_run_id=None, name="grep_pattern")
    handler.on_tool_end(ToolMessage(content=json.dumps({"status": "error", "message": "Not a directory"}), tool_call_id="t1"),
                        run_id=failing)
    handler.on_tool_start({"name": "read_file"}, "{}", run_id=working, parent_run_id=None, name="read_file")
    handler.on_tool_end("line 1", run_id=working)

    calls = [r for r in recorder.records() if r["kind"] == "tool_call"]
    assert [(c["tool_name"], c["ok"]) for c in calls] == [("grep_pattern", False), ("read_file", True)]
    assert calls[0]["error"] == "Not a directory"
