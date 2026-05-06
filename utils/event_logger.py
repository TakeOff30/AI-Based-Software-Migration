import json
from datetime import datetime
from time import perf_counter
from pathlib import Path
from typing import IO, Optional, Any

_log_file: Optional[IO[str]] = None
_PREVIEW_LIMIT = 2000


def configure_log_file(log_dir: str = "logs") -> Path:
    """
    Open a timestamped log file in `log_dir` and configure this module to
    mirror every write() call to it.  Returns the path of the opened file.
    """
    global _log_file
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = directory / f"run_{timestamp}.log"
    _log_file = log_path.open("w", encoding="utf-8")
    return log_path


def close_log_file() -> None:
    """Flush and close the active log file, if any."""
    global _log_file
    if _log_file:
        _log_file.flush()
        _log_file.close()
        _log_file = None


def write(line: str) -> None:
    """Print to stdout and, when a log file is active, write there too."""
    print(line)
    if _log_file:
        _log_file.write(line + "\n")
        _log_file.flush()


def _preview(value: Any, limit: int = _PREVIEW_LIMIT) -> str:
    if value is None:
        return "<none>"
    try:
        if isinstance(value, str):
            rendered = value
        else:
            rendered = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        rendered = str(value)
    rendered = rendered.replace("\r", "\\r")
    if len(rendered) > limit:
        return rendered[:limit] + f"... <truncated {len(rendered) - limit} chars>"
    return rendered


def log_agent_invoke_start(agent_name: str, input_summary: Any = None) -> float:
    """Log the start of a blocking agent/model invocation and return a timer."""
    write(f"  [{agent_name}] INVOKE START")
    if input_summary is not None:
        write(f"  [{agent_name}] INVOKE INPUT  {_preview(input_summary)}")
    return perf_counter()


def log_agent_invoke_end(agent_name: str, started_at: float, result: Any = None) -> None:
    """Log successful completion details for an agent/model invocation."""
    elapsed = perf_counter() - started_at
    write(f"  [{agent_name}] INVOKE END  elapsed={elapsed:.2f}s")
    if isinstance(result, dict):
        messages = result.get("messages")
        message_count = len(messages) if isinstance(messages, list) else 0
        write(
            f"  [{agent_name}] INVOKE RESULT  "
            f"keys={list(result.keys())} message_count={message_count}"
        )
    elif result is not None:
        write(
            f"  [{agent_name}] INVOKE RESULT  "
            f"type={getattr(result, '__class__', type(result)).__name__}"
        )


def log_agent_invoke_error(agent_name: str, started_at: float, error: Exception) -> None:
    """Log failed completion details for an agent/model invocation."""
    elapsed = perf_counter() - started_at
    write(
        f"  [{agent_name}] INVOKE ERROR  elapsed={elapsed:.2f}s "
        f"type={error.__class__.__name__} message={error}"
    )


def log_event(event: Any) -> None:
    author = event.author or "unknown"
    _log_tool_calls(author, event)
    _log_tool_responses(author, event)
    _log_state_delta(author, event)
    _log_final_response(author, event)


def _log_tool_calls(author: str, event: Any) -> None:
    for call in event.get_function_calls():
        args_preview = json.dumps(call.args, ensure_ascii=False)
        write(f"  [{author}] TOOL CALL  {call.name}({args_preview})")


def _log_tool_responses(author: str, event: Any) -> None:
    for resp in event.get_function_responses():
        try:
            result = json.loads(resp.response) if isinstance(resp.response, dict) else resp.response
            result_str = json.dumps(result, ensure_ascii=False)
        except Exception:
            result_str = str(resp.response)
        write(f"  [{author}] TOOL RESP  {resp.name}: {result_str}")


def _log_state_delta(author: str, event: Any) -> None:
    if not (event.actions and event.actions.state_delta):
        return
    for key, value in event.actions.state_delta.items():
        write(f"  [{author}] STATE  {key} = {value}")


def _log_final_response(author: str, event: Any) -> None:
    if not (event.is_final_response() and event.content and event.content.parts):
        return
    text = "".join(p.text for p in event.content.parts if hasattr(p, "text") and p.text)
    if text.strip():
        write(f"  [{author}] FINAL RESP  {text}")


def log_graph_node_update(node_name: str, update: Any) -> None:
    """
    Log a LangGraph node update payload in the same log sink used by ADK logs.
    """
    try:
        rendered = json.dumps(update, ensure_ascii=False, default=str)
    except Exception:
        rendered = str(update)
    write(f"  [graph:{node_name}] STATE  {rendered}")


def log_structured_output(node_name: str, structured_result: Any) -> None:
    """
    Log a Pydantic structured-output result emitted by a formatter node.
    Mirrors the per-message logging style used by `log_agent_actions`.
    """
    schema_name = getattr(structured_result, "__class__", type(structured_result)).__name__
    try:
        if hasattr(structured_result, "model_dump"):
            payload = structured_result.model_dump(mode="json")
        else:
            payload = structured_result
        rendered = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        rendered = str(structured_result)
    write(f"  [{node_name}] STRUCTURED OUTPUT  schema={schema_name} payload={_preview(rendered)}")


def _message_type(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("type") or message.get("role") or "dict")
    return getattr(message, "__class__", type(message)).__name__


def _message_content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", None)


def _message_attr(message: Any, name: str) -> Any:
    if isinstance(message, dict):
        return message.get(name)
    return getattr(message, name, None)


def _log_message_debug(agent_name: str, index: int, message: Any) -> None:
    msg_type = _message_type(message)
    content = _message_content(message)
    write(
        f"  [{agent_name}] MESSAGE[{index}]  "
        f"type={msg_type} content={_preview(content)}"
    )

    for field_name in (
        "tool_calls",
        "invalid_tool_calls",
        "additional_kwargs",
        "response_metadata",
        "usage_metadata",
    ):
        value = _message_attr(message, field_name)
        if value:
            write(f"  [{agent_name}] MESSAGE[{index}].{field_name}  {_preview(value)}")


def log_agent_actions(agent_name: str, messages: list[Any]) -> None:
    """
    Log LangChain/LangGraph agent actions from a message list.

    Captures:
    - tool calls emitted by AI messages
    - tool responses from ToolMessage entries
    - final assistant text snippets
    """
    write(f"\n{'=' * 60}\n  AGENT: {agent_name}\n{'=' * 60}")
    emitted = False
    if not messages:
        write(f"  [{agent_name}] INFO  No messages returned by agent.")
        return
    for index, message in enumerate(messages):
        _log_message_debug(agent_name, index, message)
        msg_type = getattr(message, "__class__", type(message)).__name__
        if isinstance(message, dict):
            dict_type = str(message.get("type", "")).lower()
            role = str(message.get("role", "")).lower()
            if dict_type in ("ai", "assistant") or role == "assistant":
                tool_calls = message.get("tool_calls", []) or []
                for call in tool_calls:
                    name = call.get("name", "unknown_tool") if isinstance(call, dict) else "unknown_tool"
                    args = call.get("args", {}) if isinstance(call, dict) else {}
                    fn_obj = call.get("function", {}) if isinstance(call, dict) else {}
                    if name == "unknown_tool" and isinstance(fn_obj, dict):
                        name = fn_obj.get("name", "unknown_tool")
                    if not args and isinstance(fn_obj, dict) and fn_obj.get("arguments"):
                        args = fn_obj.get("arguments")
                    try:
                        args_preview = json.dumps(args, ensure_ascii=False)
                    except Exception:
                        args_preview = str(args)
                    write(f"  [{agent_name}] TOOL CALL  {name}({args_preview})")
                    emitted = True

                content = message.get("content", "")
                if isinstance(content, str) and content.strip():
                    write(f"  [{agent_name}] FINAL RESP  {content.strip()}")
                    emitted = True
                elif isinstance(content, list):
                    text_chunks: list[str] = []
                    for part in content:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            text_chunks.append(part["text"])
                    joined = "\n".join(text_chunks).strip()
                    if joined:
                        write(f"  [{agent_name}] FINAL RESP  {joined}")
                        emitted = True
            elif dict_type == "tool" or role == "tool":
                name = message.get("name", "unknown_tool")
                content = message.get("content", "")
                if isinstance(content, list):
                    content = json.dumps(content, ensure_ascii=False, default=str)
                write(f"  [{agent_name}] TOOL RESP  {name}: {str(content)}")
                emitted = True
            continue
        if msg_type == "AIMessage":
            tool_calls = getattr(message, "tool_calls", None) or []
            if not tool_calls:
                additional = getattr(message, "additional_kwargs", {}) or {}
                tool_calls = additional.get("tool_calls", [])
            for call in tool_calls:
                fn_obj = call.get("function", {}) if isinstance(call, dict) else {}
                name = call.get("name") if isinstance(call, dict) else None
                if not name:
                    name = fn_obj.get("name", "unknown_tool")
                args = call.get("args", {}) if isinstance(call, dict) else {}
                if not args and fn_obj.get("arguments"):
                    args = fn_obj.get("arguments")
                try:
                    args_preview = json.dumps(args, ensure_ascii=False)
                except Exception:
                    args_preview = str(args)
                write(f"  [{agent_name}] TOOL CALL  {name}({args_preview})")
                emitted = True

            content = getattr(message, "content", None)
            if isinstance(content, str) and content.strip():
                write(f"  [{agent_name}] FINAL RESP  {content.strip()}")
                emitted = True
            elif isinstance(content, list):
                text_chunks: list[str] = []
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        text_chunks.append(part["text"])
                joined = "\n".join(text_chunks).strip()
                if joined:
                    write(f"  [{agent_name}] FINAL RESP  {joined}")
                    emitted = True
        elif msg_type == "ToolMessage":
            name = getattr(message, "name", "unknown_tool")
            content = getattr(message, "content", "")
            if isinstance(content, list):
                content = json.dumps(content, ensure_ascii=False, default=str)
            write(f"  [{agent_name}] TOOL RESP  {name}: {str(content)}")
            emitted = True

    if not emitted and messages:
        types = ", ".join(getattr(m, "__class__", type(m)).__name__ for m in messages)
        write(f"  [{agent_name}] INFO  No tool/action logs extracted. Message types: {types}")
