"""
after_model_callback that strips markdown code fences from LLM output before
Google ADK passes the text to pydantic for output_schema validation.

When an agent has output_schema set, ADK calls model_validate_json() on the
raw LLM response text. If the model wraps its JSON in ```json ... ``` fences,
Pydantic raises 'expected value at line 1 column 1' and crashes the pipeline.

This callback is a safety net: the prompts already instruct every agent to
output raw JSON, but if the model ignores the instruction this will save the run.
"""
import re
from typing import Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_response import LlmResponse
from google.genai import types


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
