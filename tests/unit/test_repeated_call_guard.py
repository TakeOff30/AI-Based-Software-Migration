"""An agent that resends a call that keeps failing is stopped instead of looping to the budget."""

from __future__ import annotations

import json

import httpx
import ollama
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from openrouter import errors as openrouter_errors

from models import Blackboard
from tests.conftest import minimal_migration_spec
from utils.agent_middleware import RepeatedFailingCallGuard, is_retryable_model_error
from utils.budget_tracker import BudgetExceeded, BudgetLimits

EDIT = {"file_path": "auth.py", "old_string": '\\"\\"\\"Get', "new_string": '"""Get'}
FAILED = json.dumps({"status": "error", "reason": "old_string_not_found"})


def _attempt(n: int, args: dict, result: str) -> list:
    call_id = f"c{n}"
    return [
        AIMessage(content="", tool_calls=[{"name": "compute_diff", "args": args, "id": call_id}]),
        ToolMessage(content=result, tool_call_id=call_id, name="compute_diff"),
    ]


def _next_call(args: dict) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "compute_diff", "args": args, "id": "next"}])


def _after_model(messages: list) -> dict | None:
    return RepeatedFailingCallGuard(max_failures=3).after_model({"messages": messages}, runtime=None)


def test_a_call_that_failed_three_times_is_blocked_and_the_agent_goes_on():
    history = [HumanMessage(content="task")]
    for n in range(3):
        history += _attempt(n, EDIT, FAILED)

    update = _after_model(history + [_next_call(EDIT)])

    assert "jump_to" not in update
    [blocked] = update["messages"]
    assert isinstance(blocked, ToolMessage) and blocked.tool_call_id == "next"
    assert "failed 3 times" in blocked.content and "next file" in blocked.content


def test_the_loop_ends_when_a_blocked_call_is_sent_again():
    history = [HumanMessage(content="task")]
    for n in range(3):
        history += _attempt(n, EDIT, FAILED)
    history += [_next_call(EDIT), _after_model(history + [_next_call(EDIT)])["messages"][0]]

    update = _after_model(history + [_next_call(EDIT).model_copy(update={"tool_calls": [
        {"name": "compute_diff", "args": EDIT, "id": "again"}]})])

    assert update["jump_to"] == "end"
    assert isinstance(update["messages"][-1], AIMessage) and update["messages"][-1].content.startswith("Stopped")


@pytest.mark.parametrize(
    "results, next_args",
    [
        pytest.param([FAILED, FAILED, json.dumps({"status": "success"})], EDIT, id="last-attempt-succeeded"),
        pytest.param([FAILED] * 3, {**EDIT, "old_string": '"""Get'}, id="different-call"),
    ],
)
def test_a_call_that_did_not_fail_three_times_in_a_row_goes_ahead(results, next_args):
    history = [HumanMessage(content="task")]
    for n, result in enumerate(results):
        history += _attempt(n, EDIT, result)

    assert _after_model(history + [_next_call(next_args)]) is None


def test_the_guard_ends_a_real_agent_loop():
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.tools import tool

    @tool
    def compute_diff(file_path: str, old_string: str, new_string: str) -> dict:
        """Always fails."""
        return {"status": "error", "reason": "old_string_not_found"}

    class LoopingModel(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    replies = iter(
        AIMessage(content="", id=f"m{n}", tool_calls=[{"name": "compute_diff", "args": EDIT, "id": f"c{n}"}])
        for n in range(50)
    )
    agent = create_agent(model=LoopingModel(messages=replies), tools=[compute_diff],
                         middleware=[RepeatedFailingCallGuard(max_failures=3)])

    result = agent.invoke({"messages": [HumanMessage(content="task")]}, {"recursion_limit": 100})

    tool_runs = [m for m in result["messages"] if isinstance(m, ToolMessage) and "old_string_not_found" in m.content]
    blocked = [m for m in result["messages"] if isinstance(m, ToolMessage) and m.content.startswith("Not run")]
    assert len(tool_runs) == 3 and len(blocked) == 2
    assert result["messages"][-1].content.startswith("Stopped")


def _openrouter_response(status: int) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions"))


@pytest.mark.parametrize(
    "error, retryable",
    [
        (httpx.ReadTimeout("timed out"), True),
        (ollama.ResponseError("busy", 503), True),
        (ollama.ResponseError("slow down", 429), True),
        (ollama.ResponseError("Internal Server Error (ref: 6006b831)", -1), True),
        (openrouter_errors.OpenRouterError("busy", _openrouter_response(429)), True),
        (openrouter_errors.NoResponseError("no response"), True),
        (ollama.ResponseError("bad request", 400), False),
        (openrouter_errors.OpenRouterError("bad", _openrouter_response(400)), False),
        (ValueError("bad tool args"), False),
        (BudgetExceeded("llm_calls", limits=BudgetLimits(), board=Blackboard(spec=minimal_migration_spec())), False),
    ],
)
def test_transient_model_errors_are_retryable_and_budget_stops_are_not(error, retryable):
    assert is_retryable_model_error(error) is retryable


def test_a_model_call_that_times_out_is_retried_and_a_lasting_failure_ends_the_loop_quietly():
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    from utils.agent_middleware import TransientModelRetry

    class FlakyModel(GenericFakeChatModel):
        failures: int = 0

        def _generate(self, *args, **kwargs):
            if self.failures:
                self.failures -= 1
                raise httpx.ReadTimeout("timed out")
            return super()._generate(*args, **kwargs)

    def run(failures: int):
        model = FlakyModel(messages=iter([AIMessage(content="done")]), failures=failures)
        agent = create_agent(model=model, tools=[], middleware=[TransientModelRetry(initial_delay=0)])
        return agent.invoke({"messages": [HumanMessage(content="task")]})["messages"][-1]

    assert run(failures=1).content == "done"
    assert "ReadTimeout" in run(failures=10).content


def test_a_budget_stop_inside_a_model_call_is_not_turned_into_a_reply():
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    from utils.agent_middleware import TransientModelRetry

    board = Blackboard(spec=minimal_migration_spec())

    class OverBudget(GenericFakeChatModel):
        def _generate(self, *args, **kwargs):
            raise BudgetExceeded("llm_calls", limits=BudgetLimits(), board=board)

    agent = create_agent(model=OverBudget(messages=iter([])), tools=[], middleware=[TransientModelRetry(initial_delay=0)])
    with pytest.raises(BudgetExceeded):
        agent.invoke({"messages": [HumanMessage(content="task")]})


def test_the_orchestrator_raises_once_retries_are_exhausted():
    """A provider that stays down must fail the run, not end it as a pipeline decision."""
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    from utils.agent_middleware import TransientModelRetry

    class DeadModel(GenericFakeChatModel):
        def _generate(self, *args, **kwargs):
            raise httpx.ConnectError("refused")

    agent = create_agent(model=DeadModel(messages=iter([])), tools=[],
                         middleware=[TransientModelRetry(initial_delay=0, on_exhausted="raise")])
    with pytest.raises(httpx.ConnectError):
        agent.invoke({"messages": [HumanMessage(content="task")]})


def test_a_reply_the_provider_marks_as_error_is_retried_and_a_lasting_one_ends_the_loop_with_its_reason():
    """OpenRouter answered failed Gemini calls with an empty message and finish_reason 'error'."""
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    from utils.agent_middleware import TransientModelRetry

    failed = AIMessage(content="", response_metadata={"finish_reason": "error"})

    def run(replies):
        agent = create_agent(model=GenericFakeChatModel(messages=iter(replies)), tools=[],
                             middleware=[TransientModelRetry(initial_delay=0)])
        return agent.invoke({"messages": [HumanMessage(content="task")]})["messages"][-1].content

    assert run([failed, AIMessage(content="done")]) == "done"
    assert "finish_reason 'error'" in run([failed] * 3)


def test_a_read_only_call_made_before_is_not_run_again_even_when_it_succeeded():
    """The web-search agent re-read the same five pages on every turn, 7k tokens each time."""
    from utils.agent_middleware import RepeatedCallGuard

    read = {"url": "https://www.python-httpx.org/advanced/clients/"}
    history = [HumanMessage(content="task"),
               AIMessage(content="", tool_calls=[{"name": "read_page", "args": read, "id": "r0"}]),
               ToolMessage(content=json.dumps({"status": "success", "content": "..."}), tool_call_id="r0", name="read_page")]
    again = AIMessage(content="", tool_calls=[{"name": "read_page", "args": read, "id": "r1"},
                                              {"name": "read_page", "args": {"url": "https://other.org"}, "id": "r2"}])

    update = RepeatedCallGuard(hint=" Answer now.").after_model({"messages": history + [again]}, runtime=None)

    [blocked] = update["messages"]
    assert blocked.tool_call_id == "r1" and "already made" in blocked.content and blocked.content.endswith("Answer now.")


def test_a_read_only_call_sent_again_after_it_was_blocked_ends_the_loop():
    from utils.agent_middleware import RepeatedCallGuard

    guard = RepeatedCallGuard(hint="")
    read = {"url": "https://x.org"}
    history = [HumanMessage(content="task"),
               AIMessage(content="", tool_calls=[{"name": "read_page", "args": read, "id": "r0"}]),
               ToolMessage(content="{}", tool_call_id="r0", name="read_page")]
    second = AIMessage(content="", tool_calls=[{"name": "read_page", "args": read, "id": "r1"}])
    history += [second, guard.after_model({"messages": history + [second]}, runtime=None)["messages"][0]]
    third = AIMessage(content="", tool_calls=[{"name": "read_page", "args": read, "id": "r2"}])

    assert guard.after_model({"messages": history + [third]}, runtime=None)["jump_to"] == "end"
