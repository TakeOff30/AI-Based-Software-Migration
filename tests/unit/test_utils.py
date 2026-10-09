"""Budget limits, structured LLM output coercion, and JSON extraction."""



import pytest

from models import Blackboard, MigrationOutcome
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import (
    BudgetExceeded,
    BudgetLimits,
    BudgetTracker,
    LlmCallBudgetHandler,
    build_budget_abort_outcome,
    format_budget_log_block,
    load_budget_limits,
    load_llm_timeout_seconds,
)


def test_load_budget_limits_env_override(monkeypatch):
    monkeypatch.setenv("MAX_LLM_CALLS", "42")
    monkeypatch.setenv("MAX_FIXER_ITERATIONS", "3")
    limits = load_budget_limits(overrides=None)
    assert limits.llm_calls_limit == 42
    assert limits.fixer_iterations_limit == 3


def test_load_llm_timeout_seconds_from_pipeline_toml(monkeypatch):
    monkeypatch.delenv("OLLAMA_LLM_TIMEOUT", raising=False)
    assert load_llm_timeout_seconds() == 180.0


def test_load_llm_timeout_seconds_override(monkeypatch):
    monkeypatch.delenv("OLLAMA_LLM_TIMEOUT", raising=False)
    assert load_llm_timeout_seconds(overrides={"llm_timeout_seconds": 240}) == 240.0


def test_record_llm_calls_up_to_limit():
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=3, fixer_iterations_limit=5))
    tracker.record_llm_call()
    tracker.record_llm_call()
    tracker.record_llm_call()
    assert board.llm_calls == 3
    with pytest.raises(BudgetExceeded) as exc:
        tracker.record_llm_call()
    assert exc.value.kind == "llm_calls"


def test_budget_handler_stops_a_chat_model_at_the_cap():
    """LangChain swallows callback errors unless the handler asks to raise them."""
    from langchain_core.language_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=1, fixer_iterations_limit=5))
    model = GenericFakeChatModel(messages=iter([AIMessage(content="a"), AIMessage(content="b")]))
    config = {"callbacks": [LlmCallBudgetHandler(tracker)]}

    model.invoke("first", config)
    with pytest.raises(BudgetExceeded):
        model.invoke("second", config)
    assert board.llm_calls == 1


def test_begin_fixer_iteration_up_to_limit():
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=100, fixer_iterations_limit=2))
    tracker.begin_fixer_iteration()
    tracker.begin_fixer_iteration()
    assert board.fixer_iterations == 2
    with pytest.raises(BudgetExceeded) as exc:
        tracker.begin_fixer_iteration()
    assert exc.value.kind == "fixer_iterations"


def test_build_budget_abort_outcome():
    board = Blackboard(
        spec=minimal_migration_spec(), llm_calls=100, fixer_iterations=2, wave=1,
        input_tokens=5000, output_tokens=700,
    )
    outcome = build_budget_abort_outcome(
        board,
        kind="llm_calls",
        limits=BudgetLimits(),
    )
    assert outcome.status == "abort"
    assert outcome.tests_passed is False
    assert outcome.budget_exceeded == "llm_calls"
    assert "100" in (outcome.abort_reason or "")
    assert (outcome.input_tokens, outcome.output_tokens) == (5000, 700)


def test_format_budget_log_block_contains_counters():
    board = Blackboard(spec=minimal_migration_spec(), llm_calls=7, fixer_iterations=1)
    text = format_budget_log_block(board, BudgetLimits())
    assert "llm_calls=7" in text
    assert "fixer_iterations=1" in text


from typing import Any

import pytest
from pydantic import BaseModel, Field, ValidationError

from graph.structured_output import _REPAIR_ERROR_MAX_CHARS, coerce_structured_output


class _Sample(BaseModel):
    name: str
    score: int = Field(ge=0)


class _StubModel:
    """Minimal stand-in for `BaseChatModel` exposing only what we use."""

    def __init__(self, responses: list[Any]):
        self._responses = list(responses)
        self.calls: list[str] = []

    def with_structured_output(self, schema: type[BaseModel]):
        owner = self
        captured_schema = schema

        class _Bound:
            def invoke(self, prompt: str) -> Any:
                owner.calls.append(prompt)
                if not owner._responses:
                    raise AssertionError("No more responses configured for stub")
                response = owner._responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                if isinstance(response, dict):
                    return captured_schema.model_validate(response)
                return response

        return _Bound()


class TestCoerceStructuredOutput:
    def test_returns_validated_pydantic_instance_on_first_attempt(self):
        stub = _StubModel(responses=[{"name": "ok", "score": 1}])

        result = coerce_structured_output(
            model=stub,
            schema=_Sample,
            system_prompt="format please",
            findings={"raw": "anything"},
            formatter_name="test_formatter",
            max_retries=3,
        )

        assert isinstance(result, _Sample)
        assert result.name == "ok"
        assert result.score == 1
        assert len(stub.calls) == 1

    def test_recovers_after_validation_error(self):
        bad_payload = ValidationError.from_exception_data(
            "Sample",
            [{"type": "missing", "loc": ("name",), "input": {}, "msg": "missing"}],
        )
        stub = _StubModel(responses=[bad_payload, {"name": "fixed", "score": 2}])

        result = coerce_structured_output(
            model=stub,
            schema=_Sample,
            system_prompt="format please",
            findings="raw findings",
            formatter_name="test_formatter",
            max_retries=3,
        )

        assert isinstance(result, _Sample)
        assert result.name == "fixed"
        assert len(stub.calls) == 2
        assert "Previous attempt failed schema validation" in stub.calls[1]

    def test_recovers_after_wrapped_validation_error(self):
        """LangChain often wraps Pydantic failures in OutputParserException (__cause__)."""
        inner = ValidationError.from_exception_data(
            "Sample",
            [{"type": "missing", "loc": ("name",), "input": {}, "msg": "missing"}],
        )
        wrapped = RuntimeError("opaque wrapper")
        wrapped.__cause__ = inner
        stub = _StubModel(responses=[wrapped, {"name": "fixed", "score": 2}])

        result = coerce_structured_output(
            model=stub,
            schema=_Sample,
            system_prompt="format please",
            findings="raw findings",
            formatter_name="test_formatter",
            max_retries=3,
        )

        assert isinstance(result, _Sample)
        assert result.name == "fixed"
        assert len(stub.calls) == 2
        repair = stub.calls[1]
        assert '"loc"' in repair
        assert "name" in repair

    def test_truncates_large_exception_message_in_repair_prompt(self):
        huge = "x" * (_REPAIR_ERROR_MAX_CHARS + 5000)
        stub = _StubModel(responses=[ValueError(huge), {"name": "ok", "score": 0}])

        result = coerce_structured_output(
            model=stub,
            schema=_Sample,
            system_prompt="format please",
            findings={"raw": "y"},
            formatter_name="test_formatter",
            max_retries=3,
        )

        assert isinstance(result, _Sample)
        assert len(stub.calls) == 2
        repair = stub.calls[1]
        assert "[truncated…]" in repair
        assert repair.count("x") <= _REPAIR_ERROR_MAX_CHARS + 100

    def test_invalid_json_hint_appended_when_message_mentions_invalid_json(self):
        stub = _StubModel(
            responses=[
                ValueError("Invalid json output: "),
                {"name": "ok", "score": 0},
            ]
        )

        coerce_structured_output(
            model=stub,
            schema=_Sample,
            system_prompt="format please",
            findings={"raw": "y"},
            formatter_name="test_formatter",
            max_retries=3,
        )

        assert "no markdown or prose" in stub.calls[1]

    def test_raises_after_max_retries_exhausted(self):
        err = ValidationError.from_exception_data(
            "Sample",
            [{"type": "missing", "loc": ("name",), "input": {}, "msg": "missing"}],
        )
        stub = _StubModel(responses=[err, err])

        with pytest.raises(ValueError) as excinfo:
            coerce_structured_output(
                model=stub,
                schema=_Sample,
                system_prompt="format please",
                findings={"raw": "x"},
                formatter_name="test_formatter",
                max_retries=2,
            )

        assert "after 2 attempts" in str(excinfo.value)
        assert len(stub.calls) == 2



import json

from graph.subgraphs.fixer_graph import _extract_task_payload
from utils.agent_utils import (
    extract_first_json_object,
    is_timeout_like_elapsed,
    make_chat_ollama,
    ollama_disable_streaming_for_agents,
    ollama_llm_timeout_seconds,
)


def test_make_chat_ollama_sets_default_timeout(monkeypatch):
    monkeypatch.delenv("OLLAMA_LLM_TIMEOUT", raising=False)
    monkeypatch.setenv("MODEL", "test-model")
    client = make_chat_ollama(temperature=0.1)
    assert client.client_kwargs["timeout"] == 180.0


def test_make_chat_ollama_respects_timeout_env_override(monkeypatch):
    monkeypatch.setenv("MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_LLM_TIMEOUT", "90")
    client = make_chat_ollama(temperature=0.1)
    assert client.client_kwargs["timeout"] == 90.0
    assert ollama_llm_timeout_seconds() == 90.0


def test_extract_first_json_object_ignores_trailing_prose():
    payload = {"wave_id": 1, "migration_spec": {"max_retries": 3}}
    text = json.dumps(payload) + "\n\nKey fixes needed:\n1. fix Callable import"
    parsed = extract_first_json_object(text)
    assert parsed == payload


def test_extract_task_payload_matches_fixer_graph_helper():
    payload = {"wave_id": 2, "knowledge": []}
    text = "Propose patches\n\n" + json.dumps(payload)
    assert _extract_task_payload(text) == payload


def test_is_timeout_like_elapsed_near_configured_timeout():
    assert is_timeout_like_elapsed(162.0, 180.0) is True
    assert is_timeout_like_elapsed(120.0, 180.0) is False
    assert is_timeout_like_elapsed(90.0, 0.0) is False


def test_make_chat_ollama_disable_streaming_env(monkeypatch):
    monkeypatch.setenv("MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_DISABLE_STREAMING_FOR_AGENTS", "true")
    client = make_chat_ollama(temperature=0.1)
    assert client.disable_streaming is True
    assert ollama_disable_streaming_for_agents() is True


def test_ollama_client_names_the_function_behind_each_tool_result(monkeypatch):
    """gpt-oss's template renders a result as `functions.<tool_name>`; /api/chat does not
    recover the name from tool_call_id (Ollama's OpenAI-compatible endpoint does)."""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    monkeypatch.setenv("MODEL", "test-model")
    client = make_chat_ollama(temperature=0.0)
    messages = [
        HumanMessage("fix it"),
        AIMessage("", tool_calls=[
            {"name": "read_file", "args": {}, "id": "c1"},
            {"name": "list_files", "args": {}, "id": "c2"},
        ]),
        ToolMessage("{}", tool_call_id="c1", name="read_file"),
        ToolMessage("{}", tool_call_id="c2"),
    ]

    converted = client._convert_messages_to_ollama_messages(messages)

    assert [m.get("tool_name") for m in converted if m["role"] == "tool"] == ["read_file", "list_files"]


def test_concurrent_llm_calls_never_exceed_the_cap():
    from concurrent.futures import ThreadPoolExecutor

    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=500))
    rejected = []

    def burst(_):
        for _ in range(100):
            try:
                tracker.record_llm_call()
            except BudgetExceeded:
                rejected.append(1)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(burst, range(8)))

    assert board.llm_calls == 500
    assert len(rejected) == 800 - 500


def test_budget_abort_outcome_keeps_the_failing_output_tail():
    board = Blackboard(
        spec=minimal_migration_spec(),
        last_test=TestRunSnapshot(status="failure", passed=False, raw_output_tail="x" * 9000),
    )
    outcome = build_budget_abort_outcome(board, kind="llm_calls", limits=BudgetLimits())
    assert len(outcome.test_summary) == 8000


from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from utils.agent_utils import close_dangling_tool_calls, stream_agent_to_completion


def test_stream_agent_to_completion_keeps_the_last_snapshot_on_recursion():
    class _FakeAgent:
        def stream(self, inputs, config, *, stream_mode=None):
            assert stream_mode == "values"
            yield {"messages": [HumanMessage(content="task")]}
            yield {"messages": [HumanMessage(content="task"), AIMessage(content="thinking")]}
            raise GraphRecursionError("limit")

    run = stream_agent_to_completion(_FakeAgent(), {"messages": []}, {}, agent_name="agent")

    assert run.recursion_limit_hit is True
    assert [m.content for m in run.state["messages"]] == ["task", "thinking"]


def test_close_dangling_tool_calls_answers_every_unanswered_call():
    turn = AIMessage(
        content="",
        tool_calls=[
            {"name": "web_search", "args": {"query": "a"}, "id": "c1"},
            {"name": "read_page", "args": {"url": "u"}, "id": "c2"},
        ],
    )

    closed = close_dangling_tool_calls([HumanMessage(content="task"), turn])

    assert [m.tool_call_id for m in closed[2:]] == ["c1", "c2"]
    assert all(isinstance(m, ToolMessage) for m in closed[2:])


def test_close_dangling_tool_calls_leaves_an_answered_conversation_alone():
    messages = [
        HumanMessage(content="task"),
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {}, "id": "c1"}]),
        ToolMessage(content="{}", tool_call_id="c1"),
    ]

    assert close_dangling_tool_calls(messages) == messages


def test_the_llm_call_cap_stops_the_model_call_that_would_exceed_it():
    """LangChain swallows callback exceptions unless the handler opts in; the cap was not hard."""
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from utils.budget_tracker import LlmCallBudgetHandler

    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=1))
    model = FakeListChatModel(responses=["a", "b"])
    config = {"callbacks": [LlmCallBudgetHandler(tracker)]}

    model.invoke("first", config)
    with pytest.raises(BudgetExceeded):
        model.invoke("second", config)
    assert board.llm_calls == 1
