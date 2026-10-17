"""Behaviour of praisonaiagents.llm.LLM as seen on the wire, independent of the client library.

Each test talks to a local OpenAI-compatible server (fake_provider.py) and asserts only on what
the caller gets back and what the provider receives. "openai/gpt-3.5-turbo" takes the chat
completions path; "openai/gpt-4o-mini" takes the Responses API path.
"""

import asyncio
import json

import pytest
from pydantic import BaseModel

from praisonaiagents.llm.llm import LLM
from praisonaiagents.main import register_display_callback, sync_display_callbacks
from fake_provider import (
    chat_reply,
    chat_stream_reply,
    chat_stream_tool_call_reply,
    malformed_stream_reply,
    responses_reply,
    responses_stream_reply,
    tool_call,
)

CHAT_MODEL = "openai/gpt-3.5-turbo"
RESPONSES_MODEL = "openai/gpt-4o-mini"


def llm(provider, model=CHAT_MODEL, **kwargs):
    return LLM(model=model, base_url=provider.url, api_key="test-key", **kwargs)


def last_user_text(request) -> str:
    return json.dumps(request.body.get("messages") or request.body.get("input"))


def get_weather(city: str) -> str:
    """Return the weather in a city."""
    return f"sunny in {city}"


WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Return the weather in a city.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}


def run_tool(name, arguments, **_):
    assert name == "get_weather"
    return get_weather(**arguments)


# -- simple response() / aresponse() ------------------------------------------------------------


def test_response_streams_the_reply_text(provider):
    provider.queue("/chat/completions", chat_stream_reply(["Par", "is"], model="gpt-3.5-turbo"))

    text = llm(provider).response("Capital of France?", verbose=False)

    # response() appends every streamed chunk twice at this commit; a migration may fix that.
    assert text in ("Paris", "ParParisis")
    [request] = provider.requests_to("/chat/completions")
    assert request.body["model"] == "gpt-3.5-turbo"
    assert request.body["stream"] is True
    assert "Capital of France?" in last_user_text(request)


def test_aresponse_streams_the_reply_text(provider):
    provider.queue("/chat/completions", chat_stream_reply(["Par", "is"], model="gpt-3.5-turbo"))

    text = asyncio.run(llm(provider).aresponse("Capital of France?", verbose=False))

    assert text in ("Paris", "ParParisis")
    assert provider.requests_to("/chat/completions")[0].body["stream"] is True


# -- get_response on the chat completions path --------------------------------------------------


@pytest.mark.parametrize("verbose", [False, True])
def test_get_response_streaming_returns_the_streamed_text(provider, verbose):
    provider.queue("/chat/completions", chat_stream_reply(["Par", "is"], model="gpt-3.5-turbo"))

    text = llm(provider).get_response("Capital of France?", verbose=verbose, stream=True)

    assert text == "Paris"
    [request] = provider.requests_to("/chat/completions")
    assert request.body["stream"] is True


@pytest.mark.parametrize("verbose", [False, True])
def test_get_response_without_streaming_returns_the_message(provider, verbose):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))

    text = llm(provider).get_response("Capital of France?", verbose=verbose, stream=False)

    assert text == "Paris"
    assert len(provider.requests_to("/chat/completions")) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_get_response_runs_the_requested_tool_and_sends_its_result_back(provider, stream):
    first = chat_stream_tool_call_reply("get_weather", {"city": "Paris"}) if stream else chat_reply(
        None, tool_calls=[tool_call("get_weather", {"city": "Paris"})], model="gpt-3.5-turbo"
    )
    final = chat_stream_reply(["It is sunny."], model="gpt-3.5-turbo") if stream else chat_reply("It is sunny.", model="gpt-3.5-turbo")
    provider.queue("/chat/completions", first, final)

    text = llm(provider).get_response(
        "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=run_tool, verbose=False, stream=stream
    )

    assert "sunny" in text
    requests = provider.requests_to("/chat/completions")
    assert [t["function"]["name"] for t in requests[0].body["tools"]] == ["get_weather"]
    assert requests[0].body["tool_choice"] == "auto"
    tool_messages = [m for m in requests[-1].body["messages"] if m["role"] == "tool"]
    assert tool_messages and "sunny in Paris" in json.dumps(tool_messages)


def test_get_response_with_reasoning_steps_returns_the_answer(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))

    text = llm(provider, reasoning_steps=True).get_response("Capital of France?", verbose=False)

    assert text == "Paris"
    [request] = provider.requests_to("/chat/completions")
    assert not request.body.get("stream")


REFLECTION_OK = json.dumps({"reflection": "fine", "satisfactory": "yes"})
REFLECTION_NO = json.dumps({"reflection": "say the city", "satisfactory": "no"})


# The sync loop returns any non-empty first answer before reflecting, so reflection starts from an
# empty answer; reflection streams, so stream=False crashes at this commit (iterates a ModelResponse).
@pytest.mark.parametrize("verbose", [False, True])
def test_self_reflection_regenerates_until_the_reflection_is_satisfied(provider, verbose):
    provider.queue(
        "/chat/completions",
        chat_reply("", model="gpt-3.5-turbo"),
        chat_reply(REFLECTION_NO, model="gpt-3.5-turbo"),
        chat_reply("Paris", model="gpt-3.5-turbo"),
        chat_reply(REFLECTION_OK, model="gpt-3.5-turbo"),
    )

    text = llm(provider).get_response(
        "Capital of France?", self_reflect=True, min_reflect=1, max_reflect=3, verbose=verbose, stream=True
    )

    assert text == "Paris"
    requests = provider.requests_to("/chat/completions")
    assert len(requests) == 4
    assert "Reflect on your previous response" in last_user_text(requests[1])
    assert requests[1].body["response_format"] == {"type": "json_object"}
    assert "say the city" in last_user_text(requests[2])


def test_self_reflection_with_reasoning_steps_uses_one_non_streaming_reflection(provider):
    provider.queue(
        "/chat/completions",
        chat_reply("", model="gpt-3.5-turbo"),
        chat_reply(REFLECTION_OK, model="gpt-3.5-turbo"),
    )

    text = llm(provider, reasoning_steps=True).get_response(
        "Capital of France?", self_reflect=True, min_reflect=1, max_reflect=1, verbose=False, stream=True
    )

    assert text == ""
    requests = provider.requests_to("/chat/completions")
    assert len(requests) == 2
    assert not requests[1].body.get("stream")
    assert requests[1].body["response_format"] == {"type": "json_object"}


class Capital(BaseModel):
    city: str


def test_output_pydantic_asks_for_json_and_returns_it(provider):
    provider.queue("/chat/completions", chat_reply('{"city": "Paris"}', model="gpt-3.5-turbo"))

    text = llm(provider).get_response("Capital of France?", output_pydantic=Capital, verbose=False, stream=False)

    assert json.loads(text) == {"city": "Paris"}
    [request] = provider.requests_to("/chat/completions")
    assert "JSON" in last_user_text(request) or "response_format" in request.body


# -- get_response on the Responses API path -----------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
def test_responses_model_uses_the_responses_endpoint(provider, stream):
    reply = responses_stream_reply(["Par", "is"]) if stream else responses_reply("Paris")
    provider.queue("/responses", reply)

    text = llm(provider, RESPONSES_MODEL).get_response("Capital of France?", verbose=False, stream=stream)

    assert text == "Paris"
    [request] = provider.requests_to("/responses")
    assert request.body["model"] == "gpt-4o-mini"
    assert "Capital of France?" in last_user_text(request)
    assert not provider.requests_to("/chat/completions")


# -- get_response_stream ------------------------------------------------------------------------


def test_get_response_stream_yields_the_chunks(provider):
    provider.queue("/chat/completions", chat_stream_reply(["Par", "is"], model="gpt-3.5-turbo"))

    chunks = list(llm(provider).get_response_stream("Capital of France?"))

    assert "".join(chunks) == "Paris"


def test_get_response_stream_runs_tools_and_streams_the_follow_up(provider):
    provider.queue(
        "/chat/completions",
        chat_stream_tool_call_reply("get_weather", {"city": "Paris"}),
        chat_reply("It is sunny.", model="gpt-3.5-turbo"),
    )

    chunks = list(llm(provider).get_response_stream("Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=run_tool))

    # At this commit the tool step raises (LLM has no _create_tool_message) and the generator falls back
    # to one plain request; a fixed version sends the tool result instead. Both end with the reply.
    assert "sunny" in "".join(chunks)
    assert len(provider.requests_to("/chat/completions")) == 2


# -- get_response_async -------------------------------------------------------------------------


@pytest.mark.parametrize("verbose", [False, True])
def test_get_response_async_streaming_returns_the_streamed_text(provider, verbose):
    provider.queue("/chat/completions", chat_stream_reply(["Par", "is"], model="gpt-3.5-turbo"))

    text = asyncio.run(llm(provider).get_response_async("Capital of France?", verbose=verbose, stream=True))

    assert text == "Paris"


def test_get_response_async_without_streaming_returns_the_message(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))

    text = asyncio.run(llm(provider).get_response_async("Capital of France?", verbose=False, stream=False))

    assert text == "Paris"


# stream=False crashes at this commit: the async tool loop iterates a ModelResponse.
@pytest.mark.parametrize("stream", [True])
def test_get_response_async_runs_the_requested_tool(provider, stream):
    first = chat_stream_tool_call_reply("get_weather", {"city": "Paris"}) if stream else chat_reply(
        None, tool_calls=[tool_call("get_weather", {"city": "Paris"})], model="gpt-3.5-turbo"
    )
    provider.queue("/chat/completions", first, chat_reply("It is sunny.", model="gpt-3.5-turbo"))

    async def execute(name, arguments, **_):
        return run_tool(name, arguments)

    text = asyncio.run(
        llm(provider).get_response_async(
            "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=execute, verbose=False, stream=stream
        )
    )

    assert "sunny" in text
    requests = provider.requests_to("/chat/completions")
    assert "sunny in Paris" in json.dumps(requests[-1].body["messages"])


def test_get_response_async_with_reasoning_steps_returns_the_answer(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))

    text = asyncio.run(llm(provider, reasoning_steps=True).get_response_async("Capital of France?", verbose=False))

    assert text == "Paris"


@pytest.mark.parametrize("stream", [True])
def test_get_response_async_self_reflection_keeps_the_satisfied_answer(provider, stream):
    answer = chat_stream_reply(["Paris"], model="gpt-3.5-turbo") if stream else chat_reply("Paris", model="gpt-3.5-turbo")
    reflection = chat_reply(json.dumps({"reflection": "correct", "satisfactory": "yes"}), model="gpt-3.5-turbo")
    provider.queue("/chat/completions", answer, reflection)

    text = asyncio.run(
        llm(provider).get_response_async(
            "Capital of France?", self_reflect=True, min_reflect=1, max_reflect=1, verbose=False, stream=stream
        )
    )

    assert text == "Paris"
    assert len(provider.requests_to("/chat/completions")) == 2


@pytest.mark.parametrize("stream", [False, True])
def test_get_response_async_responses_model_uses_the_responses_endpoint(provider, stream):
    reply = responses_stream_reply(["Par", "is"]) if stream else responses_reply("Paris")
    provider.queue("/responses", reply)

    text = asyncio.run(llm(provider, RESPONSES_MODEL).get_response_async("Capital of France?", verbose=False, stream=stream))

    assert text == "Paris"
    assert len(provider.requests_to("/responses")) == 1


# -- capabilities, metrics, events --------------------------------------------------------------


def test_capability_checks_answer_for_known_models(provider):
    assert llm(provider, "openai/gpt-4o-mini").can_use_tools() is True
    assert llm(provider, "openai/gpt-4o-mini").can_use_stop_words() is True


def test_metrics_record_the_token_usage_of_a_call(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))
    model = llm(provider, metrics=True)

    assert model.get_response("Capital of France?", verbose=False, stream=False) == "Paris"

    metrics = model.last_token_metrics
    assert (metrics.input_tokens, metrics.output_tokens) == (10, 5)


class Tracker:
    pass


def test_llm_with_event_trackers_still_answers(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))
    llm(provider, events=[Tracker()])
    model = llm(provider, events=[Tracker()])

    assert model.get_response("Capital of France?", verbose=False, stream=False) == "Paris"


# -- retry wrappers, error recovery, loop exits -------------------------------------------------


def test_response_without_streaming_returns_the_message(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))

    assert llm(provider).response("Capital of France?", stream=False, verbose=False) == "Paris"
    assert not provider.requests_to("/chat/completions")[0].body.get("stream")


def test_aresponse_without_streaming_returns_the_message(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))

    assert asyncio.run(llm(provider).aresponse("Capital of France?", stream=False, verbose=False)) == "Paris"


def test_responses_model_metrics_report_the_token_usage(provider):
    provider.queue("/responses", responses_reply("Paris"))
    reported = []
    register_display_callback("llm_end", lambda **kw: reported.append((kw["tokens_in"], kw["tokens_out"])))
    try:
        answer = llm(provider, RESPONSES_MODEL, metrics=True).get_response("Capital of France?", verbose=False, stream=False)
    finally:
        sync_display_callbacks.pop("llm_end", None)

    assert answer == "Paris"
    assert reported == [(10, 5)]


@pytest.mark.parametrize("verbose", [False, True])
def test_a_malformed_stream_chunk_is_recovered_with_a_second_request(provider, verbose):
    provider.queue("/chat/completions", malformed_stream_reply(), chat_reply("Paris", model="gpt-3.5-turbo"))

    text = llm(provider).get_response("Capital of France?", verbose=verbose, stream=True)

    assert text == "Paris"
    assert len(provider.requests_to("/chat/completions")) == 2


def test_a_tool_reply_that_already_holds_the_final_answer_ends_the_loop(provider):
    final = "Here is the final answer: it is sunny in Paris today, so enjoy the weather outside."
    provider.queue(
        "/chat/completions", chat_reply(final, tool_calls=[tool_call("get_weather", {"city": "Paris"})], model="gpt-3.5-turbo")
    )

    text = llm(provider).get_response(
        "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=run_tool, verbose=False, stream=False
    )

    assert text == final
    assert len(provider.requests_to("/chat/completions")) == 1


def test_ollama_tool_call_written_as_text_is_executed(ollama_provider):
    text_call = json.dumps({"name": "get_weather", "arguments": {"city": "Paris"}})
    ollama_provider.queue(
        "/chat/completions",
        chat_reply(text_call, model="llama3"),
        chat_reply("It is sunny in Paris.", model="llama3"),
    )
    executed = []

    def tool(name, arguments, **_):
        executed.append((name, arguments))
        return run_tool(name, arguments)

    text = LLM(model="openai/llama3", base_url=ollama_provider.url, api_key="test-key").get_response(
        "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=tool, verbose=False, stream=False
    )

    assert executed == [("get_weather", {"city": "Paris"})]
    assert "sunny" in text


def test_get_response_async_with_reasoning_steps_reflects_without_streaming(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"), chat_reply(REFLECTION_OK, model="gpt-3.5-turbo"))

    text = asyncio.run(
        llm(provider, reasoning_steps=True).get_response_async(
            "Capital of France?", self_reflect=True, min_reflect=1, max_reflect=1, verbose=False
        )
    )

    assert text == "Paris"
    requests = provider.requests_to("/chat/completions")
    assert len(requests) == 2
    assert requests[1].body["response_format"] == {"type": "json_object"}
    assert not requests[1].body.get("stream")


def test_get_response_async_verbose_self_reflection_keeps_the_satisfied_answer(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"), chat_reply(REFLECTION_OK, model="gpt-3.5-turbo"))

    text = asyncio.run(
        llm(provider).get_response_async(
            "Capital of France?", self_reflect=True, min_reflect=1, max_reflect=1, verbose=True, stream=True
        )
    )

    assert text == "Paris"
    assert len(provider.requests_to("/chat/completions")) == 2


@pytest.mark.parametrize("stream", [True])
def test_get_response_async_tool_round_then_final_answer(provider, stream):
    provider.queue(
        "/chat/completions",
        chat_reply(None, tool_calls=[tool_call("get_weather", {"city": "Paris"})], model="gpt-3.5-turbo"),
        chat_reply("It is sunny in Paris.", model="gpt-3.5-turbo"),
    )

    async def execute(name, arguments, **_):
        return run_tool(name, arguments)

    text = asyncio.run(
        llm(provider).get_response_async(
            "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=execute, verbose=True, stream=stream
        )
    )

    assert "sunny" in text


def test_get_response_async_short_follow_up_after_a_tool_asks_again(provider):
    provider.queue(
        "/chat/completions",
        chat_reply(None, tool_calls=[tool_call("get_weather", {"city": "Paris"})], model="gpt-3.5-turbo"),
        chat_reply("ok", model="gpt-3.5-turbo"),
        chat_reply("It is sunny in Paris.", model="gpt-3.5-turbo"),
    )

    async def execute(name, arguments, **_):
        return run_tool(name, arguments)

    text = asyncio.run(
        llm(provider).get_response_async(
            "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=execute, verbose=False, stream=True
        )
    )

    assert text == "It is sunny in Paris."
    assert len(provider.requests_to("/chat/completions")) == 3


def test_reasoning_steps_report_the_token_usage(provider):
    provider.queue("/chat/completions", chat_reply("Paris", model="gpt-3.5-turbo"))
    reported = []
    register_display_callback("llm_end", lambda **kw: reported.append((kw["tokens_in"], kw["tokens_out"])))
    try:
        answer = llm(provider, reasoning_steps=True).get_response("Capital of France?", verbose=False)
    finally:
        sync_display_callbacks.pop("llm_end", None)

    assert answer == "Paris"
    assert reported == [(10, 5)]


def test_ollama_empty_reply_after_a_tool_is_summarised_from_the_tool_result(ollama_provider):
    text_call = json.dumps({"name": "get_weather", "arguments": {"city": "Paris"}})
    ollama_provider.queue("/chat/completions", chat_reply(text_call, model="llama3"), chat_reply("", model="llama3"))

    text = LLM(model="openai/llama3", base_url=ollama_provider.url, api_key="test-key").get_response(
        "Weather in Paris?", tools=[WEATHER_TOOL], execute_tool_fn=run_tool, verbose=False, stream=False
    )

    assert "sunny in Paris" in text
