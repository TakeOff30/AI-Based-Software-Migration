"""Behaviour of dspy's model calls as seen on the wire, independent of the client library.

Each test talks to a local OpenAI-compatible server (fake_provider.py) and asserts only on what
the caller gets back and what the provider receives.
"""

import asyncio
import json

import numpy as np
import pytest

import dspy
from dspy.streaming import StreamListener, StreamResponse, streaming_response
from fake_provider import (
    USAGE,
    chat_reply,
    chat_stream_reply,
    context_window_error,
    embeddings_reply,
    rate_limit_error,
    responses_reply,
    text_reply,
)

ANSWER = "[[ ## answer ## ]]\nParis\n\n[[ ## completed ## ]]"


def lm(provider, model="openai/gpt-4o-mini", **kwargs):
    return dspy.LM(model, api_base=provider.url, api_key="test-key", cache=False, num_retries=0, **kwargs)


def prompt_text(request) -> str:
    return "\n".join(m["content"] if isinstance(m["content"], str) else json.dumps(m["content"]) for m in request.body["messages"])


def test_chat_predict_sends_one_chat_request_and_parses_the_answer(provider):
    provider.queue("/chat/completions", chat_reply(ANSWER))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    [request] = provider.requests_to("/chat/completions")
    assert request.body["model"] == "gpt-4o-mini"
    assert "Capital of France?" in prompt_text(request)
    assert not request.body.get("stream")


def test_async_chat_predict_parses_the_answer(provider):
    provider.queue("/chat/completions", chat_reply(ANSWER))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    result = asyncio.run(dspy.Predict("question -> answer").acall(question="Capital of France?"))

    assert result.answer == "Paris"
    assert len(provider.requests_to("/chat/completions")) == 1


def test_text_model_sends_one_prompt_to_the_completions_endpoint(provider):
    provider.queue("/completions", text_reply(ANSWER))
    dspy.configure(lm=lm(provider, "openai/gpt-3.5-turbo-instruct", model_type="text"), adapter=dspy.ChatAdapter())

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    [request] = provider.requests_to("/completions")
    assert request.body["model"] == "gpt-3.5-turbo-instruct"
    assert "Capital of France?" in request.body["prompt"]
    assert request.body["prompt"].endswith("BEGIN RESPONSE:")


def test_async_text_model_parses_the_answer(provider):
    provider.queue("/completions", text_reply(ANSWER))
    dspy.configure(lm=lm(provider, "openai/gpt-3.5-turbo-instruct", model_type="text"), adapter=dspy.ChatAdapter())

    result = asyncio.run(dspy.Predict("question -> answer").acall(question="Capital of France?"))

    assert result.answer == "Paris"
    assert len(provider.requests_to("/completions")) == 1


def test_responses_model_sends_one_request_to_the_responses_endpoint(provider):
    provider.queue("/responses", responses_reply(ANSWER))
    dspy.configure(lm=lm(provider, model_type="responses"), adapter=dspy.ChatAdapter())

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    [request] = provider.requests_to("/responses")
    assert request.body["model"] == "gpt-4o-mini"
    assert "Capital of France?" in json.dumps(request.body["input"])


def test_async_responses_model_parses_the_answer(provider):
    provider.queue("/responses", responses_reply(ANSWER))
    dspy.configure(lm=lm(provider, model_type="responses"), adapter=dspy.ChatAdapter())

    result = asyncio.run(dspy.Predict("question -> answer").acall(question="Capital of France?"))

    assert result.answer == "Paris"
    assert len(provider.requests_to("/responses")) == 1


def test_a_rate_limited_request_is_retried_when_retries_are_allowed(provider):
    provider.queue("/chat/completions", rate_limit_error(), chat_reply(ANSWER))
    model = dspy.LM("openai/gpt-4o-mini", api_base=provider.url, api_key="test-key", cache=False, num_retries=1)
    dspy.configure(lm=model, adapter=dspy.ChatAdapter())

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    first, second = provider.requests_to("/chat/completions")
    assert second.body == first.body


def test_tracked_usage_reports_the_token_counts_the_provider_returned(provider):
    provider.queue("/chat/completions", chat_reply(ANSWER))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter(), track_usage=True)

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    usage = result.get_lm_usage()["openai/gpt-4o-mini"]
    assert {key: usage.get(key) for key in USAGE} == USAGE


def embedder(provider):
    return dspy.Embedder(
        "openai/text-embedding-3-small", caching=False, api_base=provider.url, api_key="test-key"
    )


def test_embedder_returns_one_row_per_input(provider):
    provider.queue("/embeddings", embeddings_reply([[0.1, 0.2], [0.3, 0.4]]))

    vectors = embedder(provider)(["a", "b"])

    np.testing.assert_allclose(vectors, np.array([[0.1, 0.2], [0.3, 0.4]]))
    [request] = provider.requests_to("/embeddings")
    assert request.body["model"] == "text-embedding-3-small"
    assert request.body["input"] == ["a", "b"]


def test_async_embedder_returns_a_vector_for_a_single_input(provider):
    provider.queue("/embeddings", embeddings_reply([[0.5, 0.6]]))

    vector = asyncio.run(embedder(provider).acall("a"))

    np.testing.assert_allclose(vector, np.array([0.5, 0.6]))
    assert provider.requests_to("/embeddings")[0].body["input"] == ["a"]


def test_json_adapter_asks_a_structured_output_model_for_a_json_schema(provider):
    provider.queue("/chat/completions", chat_reply('{"answer": "Paris"}'))
    dspy.configure(lm=lm(provider), adapter=dspy.JSONAdapter())

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    [request] = provider.requests_to("/chat/completions")
    assert request.body["response_format"]["type"] == "json_schema"
    assert "answer" in json.dumps(request.body["response_format"])


def test_json_adapter_falls_back_to_json_mode_for_open_ended_outputs(provider):
    provider.queue("/chat/completions", chat_reply('{"facts": {"capital": "Paris"}}'))
    dspy.configure(lm=lm(provider), adapter=dspy.JSONAdapter())

    result = dspy.Predict("question -> facts: dict[str, str]")(question="Facts about France?")

    assert result.facts == {"capital": "Paris"}
    [request] = provider.requests_to("/chat/completions")
    assert request.body["response_format"] == {"type": "json_object"}


def get_weather(city: str) -> str:
    """Return the weather in a city."""
    return f"sunny in {city}"


class ToolQuestion(dspy.Signature):
    question: str = dspy.InputField()
    tools: list[dspy.Tool] = dspy.InputField()
    answer: str = dspy.OutputField()
    tool_calls: dspy.ToolCalls = dspy.OutputField()


def test_native_function_calling_sends_tools_and_parses_the_tool_call(provider):
    tool_call = {"id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'}}
    provider.queue("/chat/completions", chat_reply('{"answer": "checking"}', tool_calls=[tool_call]))
    dspy.configure(lm=lm(provider), adapter=dspy.JSONAdapter())

    result = dspy.Predict(ToolQuestion)(question="Weather in Paris?", tools=[dspy.Tool(get_weather)])

    [request] = provider.requests_to("/chat/completions")
    assert [t["function"]["name"] for t in request.body["tools"]] == ["get_weather"]
    [call] = result.tool_calls.tool_calls
    assert (call.name, call.args) == ("get_weather", {"city": "Paris"})


class Reasoned(dspy.Signature):
    question: str = dspy.InputField()
    reasoning: dspy.Reasoning = dspy.OutputField()
    answer: str = dspy.OutputField()


def test_reasoning_model_gets_native_reasoning_instead_of_a_reasoning_field(provider):
    provider.queue("/chat/completions", chat_reply("[[ ## answer ## ]]\n4\n\n[[ ## completed ## ]]", model="o3-mini"))
    dspy.configure(lm=lm(provider, "openai/o3-mini", temperature=1.0, max_tokens=16000), adapter=dspy.ChatAdapter())

    result = dspy.Predict(Reasoned)(question="2 + 2?")

    assert result.answer == "4"
    [request] = provider.requests_to("/chat/completions")
    assert request.body["reasoning_effort"] == "low"
    assert "[[ ## reasoning ## ]]" not in prompt_text(request)


def test_non_reasoning_model_keeps_the_reasoning_field_in_the_prompt(provider):
    reply = "[[ ## reasoning ## ]]\nadd\n\n[[ ## answer ## ]]\n4\n\n[[ ## completed ## ]]"
    provider.queue("/chat/completions", chat_reply(reply))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    result = dspy.Predict(Reasoned)(question="2 + 2?")

    assert result.answer == "4"
    [request] = provider.requests_to("/chat/completions")
    assert "reasoning_effort" not in request.body
    assert "[[ ## reasoning ## ]]" in prompt_text(request)


STREAMED_ANSWER = ["[[ ## answer ## ]]\n", "Par", "is", "\n\n[[ ## completed ## ]]"]


def test_stream_listener_yields_the_answer_field_and_the_final_prediction(provider):
    provider.queue("/chat/completions", chat_stream_reply(STREAMED_ANSWER))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())
    program = dspy.streamify(dspy.Predict("question -> answer"), stream_listeners=[StreamListener("answer")])

    async def collect():
        return [value async for value in program(question="Capital of France?")]

    values = asyncio.run(collect())

    streamed = "".join(v.chunk for v in values if isinstance(v, StreamResponse) and v.signature_field_name == "answer")
    assert streamed.strip() == "Paris"
    assert values[-1].answer == "Paris"
    assert provider.requests_to("/chat/completions")[0].body["stream"] is True


def test_streaming_response_serialises_raw_chunks_as_server_sent_events(provider):
    provider.queue("/chat/completions", chat_stream_reply(STREAMED_ANSWER))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())
    program = dspy.streamify(dspy.Predict("question -> answer"))

    async def collect():
        return [event async for event in streaming_response(program(question="Capital of France?"))]

    events = asyncio.run(collect())

    payloads = [json.loads(e.removeprefix("data: ")) for e in events if e != "data: [DONE]\n\n"]
    chunks = [p["chunk"] for p in payloads if "chunk" in p]
    assert chunks and "Par" in "".join(json.dumps(c) for c in chunks)
    assert payloads[-1] == {"prediction": {"answer": "Paris"}}
    assert events[-1] == "data: [DONE]\n\n"


def lookup(term: str) -> str:
    """Look up a term."""
    return "OBSERVATION-" + term


def react_step(thought: str, tool: str, args: dict) -> str:
    return (
        f"[[ ## next_thought ## ]]\n{thought}\n\n[[ ## next_tool_name ## ]]\n{tool}\n\n"
        f"[[ ## next_tool_args ## ]]\n{json.dumps(args)}\n\n[[ ## completed ## ]]"
    )


def test_react_truncates_the_trajectory_when_the_context_window_is_exceeded(provider):
    provider.queue(
        "/chat/completions",
        chat_reply(react_step("look it up", "lookup", {"term": "france"})),
        context_window_error(),
        chat_reply(react_step("done", "finish", {})),
        chat_reply("[[ ## reasoning ## ]]\nfound\n\n[[ ## answer ## ]]\nParis\n\n[[ ## completed ## ]]"),
    )
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    result = dspy.ReAct("question -> answer", tools=[lookup], max_iters=3)(question="Capital of France?")

    assert result.answer == "Paris"
    requests = provider.requests_to("/chat/completions")
    assert len(requests) == 4
    assert "OBSERVATION-france" in prompt_text(requests[1])
    assert "OBSERVATION-france" not in prompt_text(requests[2])


def test_chat_adapter_does_not_retry_in_json_mode_when_the_context_window_is_exceeded(provider):
    provider.queue("/chat/completions", context_window_error())
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    with pytest.raises(Exception):
        dspy.Predict("question -> answer")(question="Capital of France?")

    requests = provider.requests_to("/chat/completions")
    assert requests
    assert all("response_format" not in r.body for r in requests)


def test_chat_adapter_retries_in_json_mode_after_an_unparseable_reply(provider):
    provider.queue("/chat/completions", chat_reply("no field markers at all"), chat_reply('{"answer": "Paris"}'))
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    first, second = provider.requests_to("/chat/completions")
    assert "response_format" not in first.body
    assert "response_format" in second.body


def test_library_logging_can_be_switched_on_and_off(provider):
    provider.queue("/chat/completions", chat_reply(ANSWER))
    dspy.enable_litellm_logging()
    dspy.disable_litellm_logging()
    dspy.configure(lm=lm(provider), adapter=dspy.ChatAdapter())

    assert dspy.Predict("question -> answer")(question="Capital of France?").answer == "Paris"
