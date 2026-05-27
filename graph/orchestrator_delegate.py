"""Invoke migration subagents from orchestrator tools (avoids fragile ``task`` JSON)."""

from __future__ import annotations

import os
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage

from langchain_core.callbacks import BaseCallbackHandler

from graph.subagents.code_reviewer import (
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
    WEB_SEARCH_AGENT_NAME,
    apply_web_search_result,
    build_web_search_task,
    web_search_tools,
)
from graph.subgraphs.fixer_graph import compile_fixer_graph
from models import Blackboard, OccurrenceManifest, PatchReview, ProposedPatchBatch, ResearchDigest
from system_prompts import (
    code_reviewer_system_prompt,
    patch_reviewer_system_prompt,
    web_search_system_prompt,
)
from utils.agent_utils import make_chat_ollama
from utils.budget_tracker import BudgetTracker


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
    structured = result.get("structured_response")
    if structured is not None:
        return structured
    messages = result.get("messages") or []
    for message in reversed(messages):
        if hasattr(message, "content") and isinstance(message.content, str) and message.content.strip():
            return message.content
    return None


def invoke_code_reviewer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    orchestrator_hints: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run code-reviewer-agent and merge OccurrenceManifest onto the blackboard."""
    agent = create_agent(
        model=make_chat_ollama(temperature=0.1),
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
    result = agent.invoke(
        {"messages": [HumanMessage(content=build_code_reviewer_task(board, orchestrator_hints=orchestrator_hints))]},
        config,
    )
    structured = _structured_from_agent_result(result)
    if structured is None:
        raise ValueError("code-reviewer-agent returned no structured output")
    content = (
        structured.model_dump_json()
        if hasattr(structured, "model_dump_json")
        else str(structured)
    )
    manifest = apply_code_reviewer_result(board, content)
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
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run web-search-agent and merge ResearchDigest onto the blackboard."""
    agent = create_agent(
        model=make_chat_ollama(temperature=0.1),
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
    result = agent.invoke(
        {
            "messages": [
                HumanMessage(
                    content=build_web_search_task(
                        board,
                        target_packages=target_packages,
                        focus_apis=focus_apis,
                    )
                )
            ]
        },
        config,
    )
    structured = _structured_from_agent_result(result)
    if structured is None:
        raise ValueError("web-search-agent returned no structured output")
    content = (
        structured.model_dump_json()
        if hasattr(structured, "model_dump_json")
        else str(structured)
    )
    digest = apply_web_search_result(board, content)
    return {
        "status": "ok",
        "subagent": WEB_SEARCH_AGENT_NAME,
        "notes": len(digest.notes),
    }


def invoke_fixer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run fixer-agent subgraph and merge ProposedPatchBatch onto the blackboard."""
    graph = compile_fixer_graph(tracker)
    config = _invoke_config(
        tracker,
        recursion_limit=_recursion_limit("CODE_MIGRATOR_RECURSION_LIMIT", 48),
        agent_name=FIXER_AGENT_NAME,
        callbacks=callbacks,
    )
    result = graph.invoke(
        {"messages": [HumanMessage(content=build_fixer_task(board))]},
        config,
    )
    batch = result.get("structured_response")
    if batch is None:
        raise ValueError("fixer-agent returned no structured_response")
    if isinstance(batch, ProposedPatchBatch):
        payload = batch.model_dump_json()
    else:
        payload = str(batch)
    merged = apply_fixer_result(board, payload)
    return {
        "status": "ok",
        "subagent": FIXER_AGENT_NAME,
        "patches": len(merged.patches),
        "wave_id": merged.wave_id,
    }


def invoke_patch_reviewer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run patch-reviewer-agent and merge PatchReview onto the blackboard."""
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
        model=make_chat_ollama(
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
        recursion_limit=_recursion_limit("PATCH_REVIEWER_RECURSION_LIMIT", 32),
        agent_name=PATCH_REVIEWER_AGENT_NAME,
        callbacks=callbacks,
    )
    result = agent.invoke(
        {"messages": [HumanMessage(content=build_patch_reviewer_task(board))]},
        config,
    )
    structured = _structured_from_agent_result(result)
    if structured is None:
        raise ValueError("patch-reviewer-agent returned no structured output")
    content = (
        structured.model_dump_json()
        if hasattr(structured, "model_dump_json")
        else str(structured)
    )
    review = apply_patch_reviewer_result(board, content)
    return {
        "status": "ok",
        "subagent": PATCH_REVIEWER_AGENT_NAME,
        "batch_decision": review.batch_decision,
    }
