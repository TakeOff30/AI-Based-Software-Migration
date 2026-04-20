"""
Callbacks for the Google ADK agent pipeline.

repair_json_output:
    after_model_callback for formatter agents that have output_schema set.

    Thinking models (Qwen3, etc.) often emit multiple response parts: one or more
    prose/thinking parts followed by a final JSON part.  ADK validates the raw text
    of all parts concatenated against output_schema, which fails as soon as any
    non-JSON text appears.

    This callback iterates over every text part independently, strips markdown
    fences and <think>...</think> blocks from each, and picks the LAST part whose
    stripped content is valid JSON.  All other parts (thinking prose, tool-call
    artifacts) are discarded.

    Returns None when no part needs changing so the original response passes through
    untouched.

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
import json
import re
from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_response import LlmResponse
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from models import ValidationReport


def _strip_wrapping(text: str) -> str:
    """
    Remove <think>...</think> blocks and markdown code fences, returning the
    inner content.  If none of these wrappers are present the text is returned
    as-is (stripped of leading/trailing whitespace).
    """
    cleaned = re.sub(r'<think>.*?</think>', '', text.strip(), flags=re.DOTALL).strip()
    if not cleaned:
        cleaned = text.strip()

    fence_match = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', cleaned, re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()

    return cleaned


def on_tool_not_found(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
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
    """
    report_json = callback_context.state.get("validation_report")
    if not report_json or report_json == "null":
        return None

    try:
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
    Finds the last response part that contains valid JSON and returns a new
    LlmResponse containing only that part (plus any non-text parts).

    Thinking models emit prose parts before the final JSON answer.  Keeping all
    parts causes ADK's output_schema validation to fail on the prose.  Discarding
    every part except the last valid-JSON one is safe because the final answer is
    always the authoritative output.

    Returns None when every text part is already valid JSON (nothing to fix).
    """
    if llm_response.partial:
        return None

    if not llm_response.content or not llm_response.content.parts:
        return None

    non_text_parts = [p for p in llm_response.content.parts if not p.text]
    text_parts = [p.text for p in llm_response.content.parts if p.text]

    if not text_parts:
        return None

    last_json: Optional[str] = None
    for text in text_parts:
        candidate = _strip_wrapping(text)
        try:
            json.loads(candidate)
            last_json = candidate
        except json.JSONDecodeError:
            pass

    if last_json is None:
        return None

    # No change needed when there is only one text part and it already is valid JSON
    if len(text_parts) == 1 and last_json == text_parts[0] and not non_text_parts:
        return None

    new_parts = non_text_parts + [types.Part(text=last_json)]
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
