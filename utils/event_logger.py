import json
from datetime import datetime
from time import perf_counter
from pathlib import Path
from typing import IO, Optional, Any, Literal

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


def log_pipeline_section(node_name: str, *, phase: Literal["start", "end"] = "start") -> None:
    """Mark the beginning or completion of a LangGraph pipeline phase."""
    label = "BEGIN" if phase == "start" else "COMPLETE"
    write(f"\n{'=' * 60}")
    write(f"  {label}: {node_name}")
    write(f"{'=' * 60}")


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


def _summarize_blackboard(board: dict[str, Any]) -> dict[str, Any]:
    manifest = board.get("manifest") or {}
    proposed = board.get("proposed") or {}
    last_review = board.get("last_review") or {}
    last_test = board.get("last_test") or {}
    baseline = board.get("baseline") or {}
    return {
        "wave": board.get("wave"),
        "llm_calls": board.get("llm_calls"),
        "fixer_iterations": board.get("fixer_iterations"),
        "reviewer_rounds": board.get("reviewer_rounds"),
        "manifest_coverage": manifest.get("coverage"),
        "uncovered_packages": manifest.get("uncovered_packages"),
        "knowledge_notes": len(board.get("knowledge") or []),
        "proposed_patches": len(proposed.get("patches") or []),
        "last_review_decision": last_review.get("batch_decision"),
        "last_test_passed": last_test.get("passed"),
        "baseline_passed": baseline.get("passed"),
    }


def _compact_node_update(update: Any) -> Any:
    if not isinstance(update, dict) or "blackboard" not in update:
        return update
    compact: dict[str, Any] = {}
    for key, value in update.items():
        if key == "blackboard" and isinstance(value, dict):
            compact["blackboard_summary"] = _summarize_blackboard(value)
        else:
            compact[key] = value
    return compact


def log_graph_node_update(node_name: str, update: Any) -> None:
    """
    Log a LangGraph node update payload to the pipeline log sink.
    """
    payload = _compact_node_update(update)
    try:
        rendered = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        rendered = str(payload)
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


def _assistant_tool_calls(message: Any) -> list[Any]:
    if isinstance(message, dict):
        tool_calls = message.get("tool_calls", []) or []
        if tool_calls:
            return tool_calls
        dict_type = str(message.get("type", "")).lower()
        role = str(message.get("role", "")).lower()
        if dict_type in ("ai", "assistant") or role == "assistant":
            return []
        return []
    tool_calls = getattr(message, "tool_calls", None) or []
    if tool_calls:
        return tool_calls
    additional = getattr(message, "additional_kwargs", {}) or {}
    return additional.get("tool_calls", []) or []


def _assistant_text(message: Any) -> str:
    content = _message_content(message)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        text_chunks: list[str] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                text_chunks.append(part["text"])
        return "\n".join(text_chunks).strip()
    return ""


def _is_assistant_message(message: Any) -> bool:
    if isinstance(message, dict):
        dict_type = str(message.get("type", "")).lower()
        role = str(message.get("role", "")).lower()
        return dict_type in ("ai", "assistant") or role == "assistant"
    return _message_type(message) == "AIMessage"


def log_agent_final_response(
    agent_name: str,
    messages: list[Any],
    *,
    last_test_passed: bool | None = None,
) -> None:
    """
    Log the orchestrator's final assistant text once callbacks have already
    recorded tool and LLM activity during invoke.
    """
    if not messages:
        write(f"  [{agent_name}] INFO  No messages returned by agent.")
        return
    for message in reversed(messages):
        if not _is_assistant_message(message):
            continue
        if _assistant_tool_calls(message):
            continue
        text = _assistant_text(message)
        if text:
            if last_test_passed is False:
                write(
                    f"  [{agent_name}] WARN  Agent ended without passing tests "
                    f"(last_test_passed=false): {text}"
                )
            else:
                write(f"  [{agent_name}] FINAL RESP  {text}")
            return
    write(f"  [{agent_name}] INFO  No final assistant text in message history.")


def log_agent_actions(agent_name: str, messages: list[Any]) -> None:
    """Backward-compatible alias for ``log_agent_final_response``."""
    log_agent_final_response(agent_name, messages)
