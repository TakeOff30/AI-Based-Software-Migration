"""A local OpenAI-compatible HTTP server for tests that must not depend on the client library.

Tests point `LLM(..., base_url=server.url)` at it, queue the replies, and assert on what
reached the wire, so the same test holds for any client that speaks the OpenAI HTTP API.
"""

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Reply:
    body: dict[str, Any] | None = None
    status: int = 200
    sse_events: list[dict[str, Any]] | None = None
    raw_sse: bytes | None = None


@dataclass
class Request:
    path: str
    body: dict[str, Any]
    headers: dict[str, str]


@dataclass
class FakeProvider:
    replies: dict[str, list[Reply]] = field(default_factory=dict)
    requests: list[Request] = field(default_factory=list)
    url: str = ""

    def queue(self, path: str, *replies: Reply) -> None:
        self.replies.setdefault(path, []).extend(replies)

    def requests_to(self, path: str) -> list[Request]:
        return [r for r in self.requests if r.path == path]

    def _next_reply(self, path: str) -> Reply:
        queued = self.replies.get(path)
        if not queued:
            return Reply(status=500, body={"error": {"message": f"no reply queued for {path}", "type": "server_error"}})
        return queued.pop(0) if len(queued) > 1 else queued[0]


def _handler(provider: FakeProvider):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            path = self.path.split("?", 1)[0]
            path = path.split("/v1", 1)[1] if "/v1/" in path else path
            provider.requests.append(Request(path, json.loads(raw or b"{}"), {k.lower(): v for k, v in self.headers.items()}))
            reply = provider._next_reply(path)
            if provider.requests[-1].body.get("stream") and reply.sse_events is None and reply.raw_sse is None and reply.status == 200:
                # A real provider answers a stream request with events, whatever the test queued.
                reply = as_stream(path, reply)
            if reply.raw_sse is not None:
                self._send_raw_sse(reply.raw_sse)
            elif reply.sse_events is not None:
                self._send_sse(reply.sse_events)
            else:
                self._send_json(reply.status, reply.body or {})

        def _send_json(self, status: int, body: dict[str, Any]):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_sse(self, events: list[dict[str, Any]]):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for event in events:
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True

        def _send_raw_sse(self, data: bytes):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
            self.close_connection = True

    return Handler


def start(provider: FakeProvider, prefix: str = "") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(provider))
    provider.url = f"http://127.0.0.1:{server.server_address[1]}{prefix}/v1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def chat_reply(content: str | None, tool_calls: list[dict[str, Any]] | None = None, model: str = "gpt-4o-mini") -> Reply:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return Reply(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1700000000,
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
            "usage": USAGE,
        }
    )


def chat_stream_reply(pieces: list[str], model: str = "gpt-4o-mini") -> Reply:
    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        return {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    events = [chunk({"role": "assistant", "content": ""})]
    events += [chunk({"content": p}) for p in pieces]
    events.append(chunk({}, "stop"))
    return Reply(sse_events=events)


def text_reply(text: str, model: str = "gpt-3.5-turbo-instruct") -> Reply:
    return Reply(
        {
            "id": "cmpl-1",
            "object": "text_completion",
            "created": 1700000000,
            "model": model,
            "choices": [{"index": 0, "text": text, "logprobs": None, "finish_reason": "stop"}],
            "usage": USAGE,
        }
    )


def responses_reply(text: str, model: str = "gpt-4o-mini") -> Reply:
    return Reply(
        {
            "id": "resp_1",
            "object": "response",
            "created_at": 1700000000,
            "status": "completed",
            "model": model,
            "output": [
                {
                    "type": "message",
                    "id": "msg_1",
                    "status": "completed",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            ],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "error": None,
            "incomplete_details": None,
            "instructions": None,
            "metadata": {},
            "temperature": 0.0,
            "top_p": 1.0,
            "usage": {
                "input_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 5,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 15,
            },
        }
    )


def embeddings_reply(vectors: list[list[float]], model: str = "text-embedding-3-small") -> Reply:
    return Reply(
        {
            "object": "list",
            "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
            "model": model,
            "usage": {"prompt_tokens": 4, "total_tokens": 4},
        }
    )


def context_window_error() -> Reply:
    return Reply(
        status=400,
        body={
            "error": {
                "message": "This model's maximum context length is 128000 tokens. However, your messages resulted "
                "in 200000 tokens. Please reduce the length of the messages.",
                "type": "invalid_request_error",
                "param": "messages",
                "code": "context_length_exceeded",
            }
        },
    )


def responses_stream_reply(pieces: list[str], model: str = "gpt-4o-mini") -> Reply:
    final = responses_reply("".join(pieces), model).body
    events = [{"type": "response.created", "sequence_number": 0, "response": {**final, "status": "in_progress", "output": []}}]
    events += [
        {"type": "response.output_text.delta", "sequence_number": i + 1, "item_id": "msg_1", "output_index": 0,
         "content_index": 0, "delta": p, "logprobs": []}
        for i, p in enumerate(pieces)
    ]
    events.append({"type": "response.completed", "sequence_number": len(pieces) + 1, "response": final})
    return Reply(sse_events=events)


def tool_call(name: str, arguments: dict[str, Any], call_id: str = "call_1") -> dict[str, Any]:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def chat_stream_tool_call_reply(name: str, arguments: dict[str, Any], model: str = "gpt-3.5-turbo") -> Reply:
    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        return {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 1700000000, "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    call = {"index": 0, "id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
    return Reply(sse_events=[chunk({"role": "assistant", "content": None, "tool_calls": [call]}), chunk({}, "tool_calls")])


def as_stream(path: str, reply: Reply) -> Reply:
    body = reply.body or {}
    if path == "/responses":
        text = "".join(c["text"] for item in body["output"] for c in item.get("content", []))
        return responses_stream_reply([text] if text else [], body["model"])
    message = body["choices"][0]["message"]
    if message.get("tool_calls"):
        call = message["tool_calls"][0]
        return chat_stream_tool_call_reply(call["function"]["name"], json.loads(call["function"]["arguments"]), body["model"])
    return chat_stream_reply([message["content"] or ""], body["model"])


def malformed_stream_reply() -> Reply:
    return Reply(raw_sse=b"data: {'id': 'chatcmpl-1'}\n\ndata: [DONE]\n\n")
