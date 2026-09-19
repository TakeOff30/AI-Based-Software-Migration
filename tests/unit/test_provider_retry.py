"""Transient provider rejections are retried before an agent invocation fails."""

import pytest

from utils.agent_utils import invoke_with_provider_retry, is_transient_provider_error


class FakeBadRequest(Exception):
    pass


def _provider_400() -> Exception:
    return FakeBadRequest(
        "Error code: 400 - {'error': {'message': 'Provider returned error', 'code': 400, "
        "'metadata': {'raw': '{\"error\":{\"message\":\"unexpected content after document\"}}'}}}"
    )


def test_provider_rejection_is_recognised_and_other_errors_are_not():
    assert is_transient_provider_error(_provider_400())
    assert not is_transient_provider_error(ValueError("Error code: 400 - invalid schema"))


def test_invocation_is_retried_until_it_succeeds(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("utils.agent_utils.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def invoke():
        calls["n"] += 1
        if calls["n"] < 3:
            raise _provider_400()
        return {"messages": ["done"]}

    assert invoke_with_provider_retry(invoke, attempts=3) == {"messages": ["done"]}
    assert calls["n"] == 3


def test_persistent_rejection_raises_after_the_last_attempt(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("utils.agent_utils.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def invoke():
        calls["n"] += 1
        raise _provider_400()

    with pytest.raises(FakeBadRequest):
        invoke_with_provider_retry(invoke, attempts=3)
    assert calls["n"] == 3


def test_non_transient_errors_are_not_retried():
    calls = {"n": 0}

    def invoke():
        calls["n"] += 1
        raise ValueError("bad schema")

    with pytest.raises(ValueError):
        invoke_with_provider_retry(invoke, attempts=3)
    assert calls["n"] == 1


def test_gateway_timeouts_are_transient_too():
    assert is_transient_provider_error(
        ValueError("{'message': 'A Timeout Occurred', 'code': 504, 'metadata': {'error_type': 'timeout'}}")
    )
