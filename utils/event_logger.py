import json
from datetime import datetime
from pathlib import Path
from typing import IO, Optional, Any

_log_file: Optional[IO[str]] = None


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


def log_agent_actions(agent_name: str, messages: list[Any]) -> None:
    """
    Log LangChain/LangGraph agent actions from a message list.

    Captures:
    - tool calls emitted by AI messages
    - tool responses from ToolMessage entries
    - final assistant text snippets
    """
    write(f"\n{'=' * 60}\n  AGENT: {agent_name}\n{'=' * 60}")
    for message in messages:
        msg_type = getattr(message, "__class__", type(message)).__name__
        if msg_type == "AIMessage":
            tool_calls = getattr(message, "tool_calls", None) or []
            for call in tool_calls:
                name = call.get("name", "unknown_tool")
                args = call.get("args", {})
                try:
                    args_preview = json.dumps(args, ensure_ascii=False)
                except Exception:
                    args_preview = str(args)
                write(f"  [{agent_name}] TOOL CALL  {name}({args_preview})")

            content = getattr(message, "content", None)
            if isinstance(content, str) and content.strip():
                write(f"  [{agent_name}] FINAL RESP  {content.strip()}")
        elif msg_type == "ToolMessage":
            name = getattr(message, "name", "unknown_tool")
            content = getattr(message, "content", "")
            if isinstance(content, list):
                content = json.dumps(content, ensure_ascii=False, default=str)
            write(f"  [{agent_name}] TOOL RESP  {name}: {str(content)}")
