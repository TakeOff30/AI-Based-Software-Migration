"""Budget limits, structured LLM output coercion, and JSON extraction."""



import pytest

from models import Blackboard, MigrationOutcome
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import (
    BudgetExceeded,
    BudgetLimits,
    BudgetTracker,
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
    board = Blackboard(spec=minimal_migration_spec(), llm_calls=100, fixer_iterations=2, wave=1)
    outcome = build_budget_abort_outcome(
        board,
        kind="llm_calls",
        limits=BudgetLimits(),
    )
    assert outcome.status == "abort"
    assert outcome.tests_passed is False
    assert outcome.budget_exceeded == "llm_calls"
    assert "100" in (outcome.abort_reason or "")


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
    llm_provider,
    make_chat_ollama,
    ollama_disable_streaming_for_agents,
    ollama_llm_timeout_seconds,
    structured_response_format,
)
from langchain.agents.structured_output import ToolStrategy
from models import OccurrenceManifest


def test_make_chat_ollama_sets_default_timeout(monkeypatch):
    monkeypatch.delenv("OLLAMA_LLM_TIMEOUT", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("MODEL", "test-model")
    client = make_chat_ollama(temperature=0.1)
    assert llm_provider() == "ollama"
    assert client.client_kwargs["timeout"] == 180.0


def test_structured_response_format_uses_tool_strategy_for_openrouter(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    fmt = structured_response_format(OccurrenceManifest)
    assert isinstance(fmt, ToolStrategy)


def test_structured_response_format_uses_schema_for_ollama(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert structured_response_format(OccurrenceManifest) is OccurrenceManifest


def test_make_chat_ollama_openrouter_uses_chat_openai(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("MODEL", "openai/gpt-oss-120b:free")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OLLAMA_LLM_TIMEOUT", "120")

    client = make_chat_ollama(temperature=0.1, num_predict=512)

    assert client.__class__.__name__ == "ChatOpenAI"
    assert client.model_name == "openai/gpt-oss-120b:free"
    assert client.openai_api_base == "https://openrouter.ai/api/v1"
    assert client.max_tokens == 512
    assert client.request_timeout == 120.0


def test_make_chat_ollama_respects_timeout_env_override(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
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
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_DISABLE_STREAMING_FOR_AGENTS", "true")
    client = make_chat_ollama(temperature=0.1)
    assert client.disable_streaming is True
    assert ollama_disable_streaming_for_agents() is True
