"""Controlled pipeline failures for subagent handoffs."""

from __future__ import annotations

from typing import Any


class SubagentOutputError(Exception):
    """Subagent returned empty or unparseable structured output."""

    error_code = "invalid_subagent_output"

    def __init__(self, subagent: str, message: str) -> None:
        self.subagent = subagent
        super().__init__(message)


class SubagentPreconditionError(Exception):
    """Subagent cannot run because blackboard state is not ready."""

    error_code = "precondition_failed"

    def __init__(
        self,
        subagent: str,
        message: str,
        *,
        next_action: str | None = None,
    ) -> None:
        self.subagent = subagent
        self.next_action = next_action
        super().__init__(message)


def build_subagent_error_response(
    *,
    subagent: str,
    error_code: str,
    message: str,
    retry_allowed: bool = True,
    next_action: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Structured tool error returned to the orchestrator (never raises into LangGraph)."""
    payload: dict[str, Any] = {
        "status": "error",
        "error_code": error_code,
        "subagent": subagent,
        "message": message,
        "retry_allowed": retry_allowed,
    }
    if next_action is not None:
        payload["next_action"] = next_action
    payload.update(extra)
    return payload


def subagent_error_from_exception(
    subagent: str,
    exc: Exception,
    *,
    retry_allowed: bool = True,
    next_action: str | None = None,
) -> dict[str, Any]:
    """Map a delegate exception to a structured orchestrator tool response."""
    if isinstance(exc, SubagentPreconditionError):
        return build_subagent_error_response(
            subagent=exc.subagent,
            error_code=exc.error_code,
            message=str(exc),
            retry_allowed=False,
            next_action=exc.next_action or next_action,
        )
    if isinstance(exc, SubagentOutputError):
        return build_subagent_error_response(
            subagent=exc.subagent,
            error_code=exc.error_code,
            message=str(exc),
            retry_allowed=retry_allowed,
            next_action=next_action,
        )
    return build_subagent_error_response(
        subagent=subagent,
        error_code="subagent_failure",
        message=str(exc),
        retry_allowed=retry_allowed,
        next_action=next_action,
    )
