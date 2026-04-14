"""
Callbacks for the Google ADK agent pipeline.

repair_json_output:
    after_model_callback that strips markdown code fences from LLM output before
    Google ADK passes the text to pydantic for output_schema validation.

    When an agent has output_schema set, ADK calls model_validate_json() on the
    raw LLM response text. If the model wraps its JSON in ```json ... ``` fences,
    Pydantic raises 'expected value at line 1 column 1' and crashes the pipeline.

    This callback is a safety net: the prompts already instruct every agent to
    output raw JSON, but if the model ignores the instruction this will save the run.

on_tool_not_found:
    on_tool_error_callback that intercepts hallucinated tool names and returns a
    structured error message back to the LLM instead of crashing the pipeline.

    ADK raises ValueError when a function call names a tool not in the agent's
    tools list, then checks if any on_tool_error_callback returns a non-None
    response. If so, that response is sent to the LLM as the function result,
    allowing the agent to recover. If the callback returns None, the error
    propagates and crashes the runner.

escalate_on_terminal_validation:
    after_agent_callback for migration_validator_agent.

    After the validator writes its ValidationReport to session state, this
    callback reads next_action and sets actions.escalate = True when the value
    is "success" or "abort". That signal causes the LoopAgent to stop iterating
    instead of burning through all max_iterations regardless of outcome.

    When next_action is "retry" the callback returns None so the loop
    continues to the next iteration.
"""
import re
from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_response import LlmResponse
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from models import ValidationReport


def _extract_json(text: str) -> str:
    """
    Return the innermost JSON string from text that may contain markdown fences,
    prose, or other wrapping. Tries strategies in order:
      1. Text already starts/ends with a JSON delimiter — return as-is.
      2. Strip a ```json ... ``` or ``` ... ``` fence block.
      3. Find the first { ... } or [ ... ] span using bracket matching.
    Returns the original text unchanged if nothing cleaner is found.
    """
    stripped = text.strip()

    # Strategy 1: already looks like raw JSON
    if stripped.startswith(('{', '[')):
        return stripped

    # Strategy 2: markdown fence
    fence_match = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', stripped, re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()

    # Strategy 3: bracket extraction (handles prose + JSON)
    for open_ch, close_ch in ('{', '}'), ('[', ']'):
        candidate = _extract_balanced(stripped, open_ch, close_ch)
        if candidate:
            return candidate

    return stripped


def _extract_balanced(text: str, open_ch: str, close_ch: str) -> Optional[str]:
    """Extract the first outermost balanced bracket span from text."""
    start = text.find(open_ch)
    if start == -1:
        return None
    depth = 0
    in_string = False
    escape = False
    for i, ch in enumerate(text[start:], start):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def on_tool_not_found(
    tool: BaseTool,
    args: dict[str, Any],  # ADK passes this as keyword arg 'args', not 'tool_args'
    tool_context: ToolContext,  # noqa: ARG001 — required by OnToolErrorCallback signature
    error: Exception,
) -> Optional[dict]:
    """
    Catches unknown tool calls (LLM hallucinations) and returns an error dict
    to the agent so it can recover without crashing the pipeline.
    """
    return {
        "status": "error",
        "tool": tool.name,
        "message": str(error),
    }


def escalate_on_terminal_validation(
    callback_context: CallbackContext,
) -> Optional[types.Content]:
    """
    Reads the ValidationReport written to session state by migration_validator_agent
    and escalates the enclosing LoopAgent when next_action is "success" or "abort".

    Returning a Content object (with escalate=True on the event actions) causes the
    LoopAgent to stop. Returning None lets the loop continue to the next iteration.
    """
    report_json = callback_context.state.get("validation_report")
    if not report_json or report_json == "null":
        return None

    try:
        # ADK stores output_schema results as dicts (already deserialized) when
        # the agent uses output_key. Handle both dict and JSON-string forms.
        if isinstance(report_json, dict):
            report = ValidationReport.model_validate(report_json)
        else:
            report = ValidationReport.model_validate_json(report_json)
    except Exception:
        return None

    if report.next_action in ("success", "abort"):
        callback_context.actions.escalate = True
        return types.Content(
            role="model",
            parts=[types.Part(text=f"Pipeline terminal: next_action={report.next_action}")],
        )

    return None


def repair_json_output(
    callback_context: CallbackContext,
    llm_response: LlmResponse,
) -> Optional[LlmResponse]:
    """
    Strips markdown fences and extracts JSON from any LLM output format.
    Only modifies the response when the text is actually changed; returns None
    (leaving the original untouched) otherwise.
    """
    # Skip streaming partial chunks — only process the final complete response
    if llm_response.partial:
        return None

    if not llm_response.content or not llm_response.content.parts:
        return None

    new_parts = []
    modified = False

    for part in llm_response.content.parts:
        if not part.text:
            new_parts.append(part)
            continue

        cleaned = _extract_json(part.text)

        if cleaned == part.text:
            new_parts.append(part)
            continue

        new_parts.append(types.Part(text=cleaned))
        modified = True

    if not modified:
        return None

    return LlmResponse(
        content=types.Content(role=llm_response.content.role, parts=new_parts),
        model_version=llm_response.model_version,
        partial=llm_response.partial,
        turn_complete=llm_response.turn_complete,
        finish_reason=llm_response.finish_reason,
        usage_metadata=llm_response.usage_metadata,
        error_code=llm_response.error_code,
        error_message=llm_response.error_message,
        interrupted=llm_response.interrupted,
        custom_metadata=llm_response.custom_metadata,
    )
