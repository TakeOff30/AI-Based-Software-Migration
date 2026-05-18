"""Unit tests for `graph.structured_output.coerce_structured_output`."""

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
