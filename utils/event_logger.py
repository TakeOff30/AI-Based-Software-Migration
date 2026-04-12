import json
import textwrap

from google.adk.events import Event

def log_event(event: Event) -> None:
    author = event.author or "unknown"
    _log_tool_calls(author, event)
    _log_tool_responses(author, event)
    _log_state_delta(author, event)
    _log_final_response(author, event)


def _log_tool_calls(author: str, event: Event) -> None:
    for call in event.get_function_calls():
        args_preview = json.dumps(call.args, ensure_ascii=False)
        print(f"  [{author}] TOOL CALL  {call.name}({args_preview})")


def _log_tool_responses(author: str, event: Event) -> None:
    for resp in event.get_function_responses():
        try:
            result = json.loads(resp.response) if isinstance(resp.response, dict) else resp.response
            result_str = json.dumps(result, ensure_ascii=False)
        except Exception:
            result_str = str(resp.response)
        print(f"  [{author}] TOOL RESP  {resp.name}: {result_str}")


def _log_state_delta(author: str, event: Event) -> None:
    if not (event.actions and event.actions.state_delta):
        return
    for key, value in event.actions.state_delta.items():
        value_str = str(value)
        print(f"  [{author}] STATE  {key} = {value_str}")


def _log_final_response(author: str, event: Event) -> None:
    if not (event.is_final_response() and event.content and event.content.parts):
        return
    text = "".join(p.text for p in event.content.parts if hasattr(p, "text") and p.text)
    if text.strip():
        print(f"  [{author}] FINAL RESP  {text}")
