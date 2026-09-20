"""Invoke migration subagents from orchestrator tools (avoids fragile ``task`` JSON)."""

from __future__ import annotations

import os
from typing import Any, TypeVar

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.callbacks import BaseCallbackHandler
from pydantic import BaseModel, ValidationError

from graph.subagents.code_reviewer import (
    code_reviewer_num_predict,
    CODE_REVIEWER_AGENT_NAME,
    apply_code_reviewer_result,
    build_code_reviewer_task,
    code_reviewer_tools,
)
from graph.subagents.fixer import (
    FIXER_AGENT_NAME,
    apply_fixer_result,
    build_fixer_task,
)
from graph.subagents.patch_reviewer import (
    PATCH_REVIEWER_AGENT_NAME,
    apply_patch_reviewer_result,
    build_patch_reviewer_task,
    build_trivial_patch_review,
    patch_reviewer_num_predict,
    patch_reviewer_tools,
)
from graph.subagents.web_search import (
    web_search_num_predict,
    WEB_SEARCH_AGENT_NAME,
    apply_web_search_result,
    build_web_search_task,
    web_search_tools,
)
from graph.pipeline_errors import SubagentOutputError, SubagentPreconditionError
from graph.subagent_results import format_subagent_task_message, parse_subagent_structured_output
from graph.migrator_findings import classify_fixer_zero_patch_reason
from graph.subgraphs.fixer_graph import compile_fixer_graph
from models import Blackboard, OccurrenceManifest, PatchReview, ProposedPatchBatch, ResearchDigest
from system_prompts import (
    code_reviewer_system_prompt,
    patch_reviewer_system_prompt,
    web_search_system_prompt,
)
from utils.chat_models import make_chat_model
from utils.agent_utils import invoke_with_provider_retry
from utils.budget_tracker import BudgetTracker

T = TypeVar("T", bound=BaseModel)


def _recursion_limit(env_key: str, default: int) -> int:
    return max(12, int(os.getenv(env_key, str(default))))


def _invoke_config(
    tracker: BudgetTracker,
    *,
    recursion_limit: int,
    agent_name: str,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "recursion_limit": recursion_limit,
        "configurable": {"budget_tracker": tracker},
        "metadata": {
            "run_name": agent_name,
            "lc_agent_name": agent_name,
        },
    }
    if callbacks:
        config["callbacks"] = callbacks
    return config


def _structured_from_agent_result(result: dict[str, Any]) -> Any:
    """Return structured agent output; ignore tool/human messages."""
    structured = result.get("structured_response")
    if structured is not None:
        return structured
    messages = result.get("messages") or []
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            continue
        if isinstance(message, HumanMessage):
            continue
        if isinstance(message, AIMessage):
            content = message.content
            if isinstance(content, str) and content.strip():
                return content
            continue
        if type(message).__name__ == "AIMessage":
            content = getattr(message, "content", None)
            if isinstance(content, str) and content.strip():
                return content
    return None


def _parse_structured_candidate(raw: Any, schema: type[T]) -> tuple[T | None, str | None]:
    """Try to coerce agent output into *schema*; return (instance, error_message)."""
    if raw is None:
        return None, "agent returned no structured output"
    if isinstance(raw, schema):
        return raw, None
    if isinstance(raw, BaseModel):
        try:
            return schema.model_validate(raw.model_dump(mode="json")), None
        except ValidationError as exc:
            return None, str(exc.errors())
    text = raw if isinstance(raw, str) else str(raw)
    try:
        return parse_subagent_structured_output(text, schema), None
    except ValueError as exc:
        return None, str(exc)


def _repair_message(schema: type[BaseModel], error: str) -> HumanMessage:
    return HumanMessage(
        content=(
            f"Your previous response could not be parsed as valid {schema.__name__} JSON.\n"
            f"Validation error:\n{error}\n\n"
            "Reply with exactly one JSON object matching the schema. "
            "No markdown fences or prose."
        )
    )


def _invoke_agent_with_structured_repair(
    agent: Any,
    *,
    initial_messages: list[HumanMessage],
    config: dict[str, Any],
    schema: type[T],
    agent_name: str,
) -> T:
    """Invoke an agent once; on parse failure, one repair turn with the validation error."""
    result = invoke_with_provider_retry(lambda: agent.invoke({"messages": initial_messages}, config))
    parsed, error = _parse_structured_candidate(_structured_from_agent_result(result), schema)
    if parsed is not None:
        return parsed

    repair_error = error or "unknown parse error"
    prior_messages = list(result.get("messages") or initial_messages)
    repair_result = invoke_with_provider_retry(
        lambda: agent.invoke(
            {"messages": prior_messages + [_repair_message(schema, repair_error)]},
            config,
        )
    )
    parsed2, error2 = _parse_structured_candidate(
        _structured_from_agent_result(repair_result),
        schema,
    )
    if parsed2 is not None:
        return parsed2

    raise SubagentOutputError(
        agent_name,
        f"{agent_name} returned unparseable structured output after repair. "
        f"Last error: {error2 or repair_error}",
    )


def _task_message(
    json_payload: str,
    orchestrator_instructions: str | None = None,
) -> HumanMessage:
    return HumanMessage(
        content=format_subagent_task_message(json_payload, orchestrator_instructions)
    )


def invoke_code_reviewer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    orchestrator_hints: str | None = None,
    orchestrator_instructions: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run code-reviewer-agent and merge OccurrenceManifest onto the blackboard."""
    instructions = orchestrator_instructions if orchestrator_instructions is not None else orchestrator_hints
    agent = create_agent(
        model=make_chat_model(temperature=0.1, num_predict=code_reviewer_num_predict()),
        tools=code_reviewer_tools(),
        system_prompt=code_reviewer_system_prompt,
        response_format=OccurrenceManifest,
        name=CODE_REVIEWER_AGENT_NAME,
    )
    config = _invoke_config(
        tracker,
        recursion_limit=_recursion_limit("CODE_REVIEWER_RECURSION_LIMIT", 48),
        agent_name=CODE_REVIEWER_AGENT_NAME,
        callbacks=callbacks,
    )
    task_json = build_code_reviewer_task(
        board,
        orchestrator_instructions=instructions,
    )
    manifest = _invoke_agent_with_structured_repair(
        agent,
        initial_messages=[_task_message(task_json, instructions)],
        config=config,
        schema=OccurrenceManifest,
        agent_name=CODE_REVIEWER_AGENT_NAME,
    )
    apply_code_reviewer_result(board, manifest.model_dump_json())
    return {
        "status": "ok",
        "subagent": CODE_REVIEWER_AGENT_NAME,
        "coverage": manifest.coverage,
        "occurrences": len(manifest.occurrences),
        "uncovered_packages": manifest.uncovered_packages,
    }


def invoke_web_search(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    target_packages: list[str] | None = None,
    focus_apis: list[str] | None = None,
    orchestrator_instructions: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run web-search-agent and merge ResearchDigest onto the blackboard."""
    agent = create_agent(
        model=make_chat_model(temperature=0.1, num_predict=web_search_num_predict()),
        tools=web_search_tools(),
        system_prompt=web_search_system_prompt,
        response_format=ResearchDigest,
        name=WEB_SEARCH_AGENT_NAME,
    )
    config = _invoke_config(
        tracker,
        recursion_limit=_recursion_limit("WEB_SEARCH_RECURSION_LIMIT", 32),
        agent_name=WEB_SEARCH_AGENT_NAME,
        callbacks=callbacks,
    )
    task_json = build_web_search_task(
        board,
        target_packages=target_packages,
        focus_apis=focus_apis,
        orchestrator_instructions=orchestrator_instructions,
    )
    digest = _invoke_agent_with_structured_repair(
        agent,
        initial_messages=[_task_message(task_json, orchestrator_instructions)],
        config=config,
        schema=ResearchDigest,
        agent_name=WEB_SEARCH_AGENT_NAME,
    )
    apply_web_search_result(board, digest.model_dump_json())
    return {
        "status": "ok",
        "subagent": WEB_SEARCH_AGENT_NAME,
        "notes": len(digest.notes),
    }


def invoke_fixer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    orchestrator_instructions: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run fixer-agent subgraph and merge ProposedPatchBatch onto the blackboard."""
    graph = compile_fixer_graph(tracker)
    config = _invoke_config(
        tracker,
        recursion_limit=_recursion_limit("CODE_MIGRATOR_RECURSION_LIMIT", 40),
        agent_name=FIXER_AGENT_NAME,
        callbacks=callbacks,
    )
    task_json = build_fixer_task(board, orchestrator_instructions=orchestrator_instructions)
    result = graph.invoke(
        {"messages": [_task_message(task_json, orchestrator_instructions)]},
        config,
    )
    batch = result.get("structured_response")
    if batch is None:
        raise SubagentOutputError(
            FIXER_AGENT_NAME,
            "fixer-agent returned no structured_response",
        )
    if isinstance(batch, ProposedPatchBatch):
        payload = batch.model_dump_json()
    else:
        payload = str(batch)
    merged = apply_fixer_result(board, payload)
    response: dict[str, Any] = {
        "status": "ok",
        "subagent": FIXER_AGENT_NAME,
        "patches": len(merged.patches),
        "wave_id": merged.wave_id,
    }
    if not merged.patches:
        findings = result.get("migrator_findings") or {}
        response["reason"] = classify_fixer_zero_patch_reason(findings)
    return response


def invoke_patch_reviewer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    orchestrator_instructions: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run patch-reviewer-agent and merge PatchReview onto the blackboard."""
    if board.proposed is None or not board.proposed.patches:
        raise SubagentPreconditionError(
            PATCH_REVIEWER_AGENT_NAME,
            "patch-reviewer requires a non-empty ProposedPatchBatch",
            next_action="run_fixer",
        )

    trivial = build_trivial_patch_review(board)
    if trivial is not None:
        apply_patch_reviewer_result(board, trivial.model_dump_json())
        return {
            "status": "ok",
            "subagent": PATCH_REVIEWER_AGENT_NAME,
            "batch_decision": trivial.batch_decision,
            "fast_path": True,
        }

    agent = create_agent(
        model=make_chat_model(
            temperature=0.1,
            num_predict=patch_reviewer_num_predict(),
        ),
        tools=patch_reviewer_tools(),
        system_prompt=patch_reviewer_system_prompt,
        response_format=PatchReview,
        name=PATCH_REVIEWER_AGENT_NAME,
    )
    config = _invoke_config(
        tracker,
        recursion_limit=_recursion_limit("PATCH_REVIEWER_RECURSION_LIMIT", 16),
        agent_name=PATCH_REVIEWER_AGENT_NAME,
        callbacks=callbacks,
    )
    task_json = build_patch_reviewer_task(
        board,
        orchestrator_instructions=orchestrator_instructions,
    )
    review = _invoke_agent_with_structured_repair(
        agent,
        initial_messages=[_task_message(task_json, orchestrator_instructions)],
        config=config,
        schema=PatchReview,
        agent_name=PATCH_REVIEWER_AGENT_NAME,
    )
    apply_patch_reviewer_result(board, review.model_dump_json())
    return {
        "status": "ok",
        "subagent": PATCH_REVIEWER_AGENT_NAME,
        "batch_decision": review.batch_decision,
    }
