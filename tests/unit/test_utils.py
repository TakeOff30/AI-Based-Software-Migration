"""Budget limits, structured LLM output coercion, and JSON extraction."""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, Field, ValidationError

from graph.structured_output import coerce_structured_output
from models import Blackboard
from tests.conftest import minimal_migration_spec
from utils.agent_utils import (
    close_dangling_tool_calls,
    extract_first_json_object,
    make_chat_ollama,
    stream_agent_to_completion,
)
from utils.budget_tracker import (
    BudgetExceeded,
    BudgetLimits,
    BudgetTracker,
    LlmCallBudgetHandler,
    build_budget_abort_outcome,
)


@pytest.mark.parametrize(
    ("kind", "spend", "counter"),
    [
        ("llm_calls", BudgetTracker.record_llm_call, "llm_calls"),
        ("fixer_iterations", BudgetTracker.begin_fixer_iteration, "fixer_iterations"),
    ],
)
def test_budget_counters_stop_at_their_limit(kind, spend, counter):
    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=2, fixer_iterations_limit=2))
    spend(tracker)
    spend(tracker)
    assert getattr(board, counter) == 2
    with pytest.raises(BudgetExceeded) as exc:
        spend(tracker)
    assert exc.value.kind == kind


def test_budget_handler_stops_a_chat_model_at_the_cap():
    """LangChain swallows callback errors unless the handler asks to raise them."""
    from langchain_core.language_models import GenericFakeChatModel

    board = Blackboard(spec=minimal_migration_spec())
    tracker = BudgetTracker(board, BudgetLimits(llm_calls_limit=1, fixer_iterations_limit=5))
    model = GenericFakeChatModel(messages=iter([AIMessage(content="a"), AIMessage(content="b")]))
    config = {"callbacks": [LlmCallBudgetHandler(tracker)]}

    model.invoke("first", config)
    with pytest.raises(BudgetExceeded):
        model.invoke("second", config)
    assert board.llm_calls == 1


def test_concurrent_llm_calls_never_exceed_the_cap():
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


def _missing_name() -> ValidationError:
    return ValidationError.from_exception_data(
        "Sample",
        [{"type": "missing", "loc": ("name",), "input": {}, "msg": "missing"}],
    )


class TestCoerceStructuredOutput:
    def test_recovers_after_validation_error(self):
        stub = _StubModel(responses=[_missing_name(), {"name": "fixed", "score": 2}])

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
        wrapped = RuntimeError("opaque wrapper")
        wrapped.__cause__ = _missing_name()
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

    def test_raises_after_max_retries_exhausted(self):
        err = _missing_name()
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


def test_extract_first_json_object_ignores_trailing_prose():
    payload = {"wave_id": 1, "migration_spec": {"max_retries": 3}}
    text = json.dumps(payload) + "\n\nKey fixes needed:\n1. fix Callable import"
    parsed = extract_first_json_object(text)
    assert parsed == payload


def test_ollama_client_names_the_function_behind_each_tool_result(monkeypatch):
    """gpt-oss's template renders a result as `functions.<tool_name>`; /api/chat does not
    recover the name from tool_call_id (Ollama's OpenAI-compatible endpoint does)."""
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
