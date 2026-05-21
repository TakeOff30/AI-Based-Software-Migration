"""Helpers for coercing free-form agent output into validated Pydantic models.

All formatter nodes share this code path. It wraps
`BaseChatModel.with_structured_output(schema)` with a small repair loop that
re-prompts the model with the previous validation error when the first attempt
returns something that does not match the schema.
"""

import json
from typing import Any

from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, ValidationError

from utils import (
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
)

# Bound repair prompts when LangChain wraps huge completions in OutputParserException.
_REPAIR_ERROR_MAX_CHARS = 7000


def _validation_errors_json_from_chain(exc: BaseException) -> str | None:
    """If *exc* or any ``__cause__`` is ValidationError, return its errors as JSON."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ValidationError):
            return json.dumps(cur.errors(), indent=2, default=str)
        cur = cur.__cause__
    return None


def _truncate(s: str, max_chars: int) -> str:
    if len(s) <= max_chars:
        return s
    return s[:max_chars] + "\n[truncated…]"


def _format_findings(findings: Any) -> str:
    if findings is None:
        return "null"
    if isinstance(findings, str):
        return findings
    if isinstance(findings, BaseModel):
        return findings.model_dump_json(indent=2)
    return json.dumps(findings, indent=2, default=str)


def coerce_structured_output(
    model: BaseChatModel,
    schema: type[BaseModel],
    system_prompt: str,
    findings: Any,
    *,
    formatter_name: str,
    max_retries: int = 3,
    invoke_config: dict[str, Any] | None = None,
) -> BaseModel:
    """Convert raw findings into a validated Pydantic instance.

    Uses the model's native structured-output mode (Ollama JSON schema for
    `ChatOllama`). On schema validation failure, re-invokes the model up to
    `max_retries` times, embedding the previous validation errors in the
    repair prompt.
    """
    findings_text = _format_findings(findings)
    structured_model = model.with_structured_output(schema)

    last_error: str | None = None
    for attempt in range(1, max_retries + 1):
        repair_section = ""
        if last_error:
            repair_section = (
                "\n\nPrevious attempt failed schema validation:\n"
                f"{last_error}\n"
                "Fix every error and re-emit the full object that conforms to the schema."
            )

        prompt = (
            f"{system_prompt}\n\n"
            f"Input:\n{findings_text}"
            f"{repair_section}"
        )

        started_at = log_agent_invoke_start(
            formatter_name,
            {"prompt_chars": len(prompt), "attempt": attempt, "schema": schema.__name__},
        )
        try:
            if invoke_config:
                result = structured_model.invoke(prompt, invoke_config)
            else:
                result = structured_model.invoke(prompt)
            log_agent_invoke_end(formatter_name, started_at, result)
        except ValidationError as exc:
            log_agent_invoke_error(formatter_name, started_at, exc)
            last_error = json.dumps(exc.errors(), indent=2, default=str)
            continue
        except Exception as exc:
            log_agent_invoke_error(formatter_name, started_at, exc)
            resolved = _validation_errors_json_from_chain(exc)
            if resolved is not None:
                last_error = resolved
            else:
                last_error = _truncate(str(exc), _REPAIR_ERROR_MAX_CHARS)
                if "invalid json" in str(exc).lower():
                    last_error += (
                        "\nReturn exactly one JSON object matching the schema; "
                        "no markdown or prose."
                    )
            continue

        if isinstance(result, schema):
            return result

        if isinstance(result, dict):
            try:
                return schema.model_validate(result)
            except ValidationError as exc:
                last_error = json.dumps(exc.errors(), indent=2, default=str)
                continue

        last_error = f"Unexpected structured output type: {type(result).__name__}"

    raise ValueError(
        f"Structured output coercion to {schema.__name__} failed after "
        f"{max_retries} attempts. Last error: {last_error}"
    )
