"""LangGraph fixer subgraph: propose patches → format ``ProposedPatchBatch``."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from graph.migrator_findings import (
    augment_migrator_findings,
    build_proposed_patch_batch,
    collect_migrator_findings,
    to_prompt_json,
)
from graph.manifest_prompt import ManifestPromptRenderer
from graph.subgraphs.fixer_state import FixerGraphState
from models import OccurrenceManifest
from system_prompts import fixer_migrator_system_prompt
from tools.staged_workspace import StagedWorkspace
from utils.agent_utils import (
    message_text,
    extract_first_json_object,
    invoke_with_provider_retry,
    make_chat_model,
)
from utils.agent_middleware import RepeatedFailingCallGuard, TransientModelRetry
from utils.budget_tracker import BudgetTracker
from utils.unified_diff import apply_unified_diff

#: Sampling temperature of the fixer's migrator agent; recorded by the case study.
FIXER_TEMPERATURE = 0.1

logger = logging.getLogger(__name__)

_DEFAULT_FIXER_NUM_PREDICT = 4096


def fixer_num_predict() -> int | None:
    """Max generated tokens for fixer migrator LLM calls (``FIXER_NUM_PREDICT``)."""
    raw = os.getenv("FIXER_NUM_PREDICT", str(_DEFAULT_FIXER_NUM_PREDICT)).strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    return int(raw)


def migrator_recursion_limit() -> int:
    return max(12, int(os.getenv("CODE_MIGRATOR_RECURSION_LIMIT", "40")))


def _merge_invoke_config(
    config: RunnableConfig,
    *,
    recursion_limit: int,
) -> dict[str, Any]:
    merged: dict[str, Any] = {"recursion_limit": recursion_limit}
    if config:
        for key in ("callbacks", "tags", "metadata", "configurable"):
            if key in config:
                merged[key] = config[key]
    return merged


def fixer_migrator_tools(workspace: StagedWorkspace) -> list[StructuredTool]:
    """Fixer migrator: `read_file` and partial edits via `compute_diff` on a staged copy."""
    return workspace.tools()


def _extract_task_payload(message_text: str) -> dict[str, Any]:
    payload = extract_first_json_object(message_text)
    if payload is None:
        raise ValueError("Fixer task message must contain a JSON payload object.")
    return payload


def parse_fixer_task_node(state: FixerGraphState, config: RunnableConfig) -> dict[str, Any]:
    """Parse orchestrator task JSON from the sole HumanMessage."""
    configurable = (config or {}).get("configurable") or {}
    tracker = configurable.get("budget_tracker")
    if tracker is not None:
        tracker.begin_fixer_iteration()

    messages = state.get("messages") or []
    human: HumanMessage | None = None
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            human = message
            break
    if human is None:
        raise ValueError("Fixer subgraph requires a HumanMessage task brief.")

    content = human.content
    if isinstance(content, list):
        text_parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        text = "\n".join(text_parts)
    else:
        text = str(content)

    payload = _extract_task_payload(text)
    spec = payload.get("migration_spec") or {}
    max_retries = int(spec.get("max_retries", 3) or 3)
    return {
        "migration_spec": spec,
        "occurrence_manifest": payload.get("occurrence_manifest"),
        "knowledge": payload.get("knowledge") or [],
        "prior_proposed": payload.get("prior_proposed"),
        "carry_over": payload.get("carry_over") or [],
        "fixer_directives": payload.get("fixer_directives"),
        "last_test": payload.get("last_test"),
        "wave_id": int(payload.get("wave_id", 1)),
        "subgraph_pass": 1,
        "max_subgraph_retries": max_retries,
    }


def _build_fixer_migrator_agent(workspace: StagedWorkspace):
    return create_agent(
        model=make_chat_model(
            temperature=FIXER_TEMPERATURE,
            num_predict=fixer_num_predict(),
        ),
        tools=fixer_migrator_tools(workspace),
        system_prompt=fixer_migrator_system_prompt,
        middleware=[TransientModelRetry(), RepeatedFailingCallGuard()],
        name="fixer_migrator_agent",
    )


EMPTY_REPLY_NUDGE = (
    "Your last reply was empty: it was cut off before you wrote anything. Continue where you "
    "stopped: make the remaining edits with compute_diff, or reply with a one-line summary if "
    "every required edit is done."
)


def fixer_empty_reply_retries() -> int:
    """Times a round continues after the migrator ends with an empty reply (``FIXER_EMPTY_REPLY_RETRIES``)."""
    return max(0, int(os.getenv("FIXER_EMPTY_REPLY_RETRIES", "2")))


def _ends_with_empty_reply(messages: list[BaseMessage]) -> bool:
    last = messages[-1] if messages else None
    return isinstance(last, AIMessage) and not last.tool_calls and not message_text(last).strip()


def _stream_messages(agent: Any, inputs: dict[str, Any], invoke_config: dict[str, Any]) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    try:
        for state in agent.stream(inputs, invoke_config, stream_mode="values"):
            if isinstance(state, dict) and state.get("messages"):
                messages = state["messages"]
    except GraphRecursionError as exc:
        logger.warning(
            "fixer_migrator_agent hit recursion limit; keeping %d message(s): %s",
            len(messages),
            exc,
        )
    return messages


def _invoke_migrator_collecting_messages(
    agent: Any,
    user_message: str,
    invoke_config: dict[str, Any],
) -> list[BaseMessage]:
    """Stream the agent's full message state so every ``compute_diff`` tool result is kept.

    Using ``stream_mode="values"`` yields the cumulative conversation after each step, so
    the final (often short) agent turn cannot drop earlier ``ToolMessage`` outputs, and a
    recursion-limit stop still retains the last complete snapshot.

    An empty final reply is not a decision to stop: a reasoning model can spend a whole call
    thinking and be cut off at the output limit. The conversation then continues, without the
    empty reply, a bounded number of times.
    """
    messages = _stream_messages(agent, {"messages": [{"role": "user", "content": user_message}]}, invoke_config)
    for attempt in range(fixer_empty_reply_retries()):
        if not _ends_with_empty_reply(messages):
            break
        logger.warning("fixer_migrator_agent ended with an empty reply; continuing (%d)", attempt + 1)
        continued = _stream_messages(
            agent, {"messages": [*messages[:-1], HumanMessage(content=EMPTY_REPLY_NUDGE)]}, invoke_config
        )
        messages = continued or messages
    return messages


def _render_manifest(state: FixerGraphState) -> str:
    """One line per file and member with its api_status; `*` marks members the failures name."""
    raw = state.get("occurrence_manifest")
    manifest = OccurrenceManifest.model_validate(raw) if isinstance(raw, dict) else raw
    spec = state.get("migration_spec") or {}
    root = Path(str(spec.get("target_repo_path") or "."))
    last_test = state.get("last_test") or {}
    error_text = "\n".join(
        part for part in (
            str(state.get("fixer_directives") or ""),
            str(last_test.get("raw_output_tail") or "") if isinstance(last_test, dict) else "",
        ) if part
    )
    return ManifestPromptRenderer(root).render(manifest, error_text=error_text or None)


def stage_carry_over(workspace: StagedWorkspace, carry_over: list[dict[str, Any]] | None) -> list[str]:
    """Stage the patches of a batch that was proposed but not applied; return the staged files.

    After a `revise` the next round starts from those edits, so the fixer corrects them
    instead of redoing the file. A patch that no longer applies to disk is left out.
    """
    staged: list[str] = []
    for patch in carry_over or []:
        path = Path(str(patch.get("file_path") or ""))
        if not path.is_file():
            continue
        content = apply_unified_diff(path.read_text(encoding="utf-8"), str(patch.get("unified_diff") or ""))
        if content is None:
            logger.warning("carry-over patch for %s no longer applies; dropped", path)
            continue
        workspace.stage(str(path), content)
        staged.append(str(path))
    return staged


def stage_recovered_inline_edits(workspace: StagedWorkspace, findings: dict[str, Any]) -> dict[str, str]:
    """Stage the edits recovered from the final message (if any) and return all staged files."""
    if findings.get("inline_edits_recovered"):
        for output in findings.get("essential_tool_outputs") or []:
            content = output.get("content") or {}
            workspace.compute_diff(
                str(content.get("file_path") or ""),
                str(content.get("old_string") or ""),
                str(content.get("new_string") or ""),
            )
    return workspace.changed_files()


def propose_patches_node(
    state: FixerGraphState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """ReAct migrator pass; stores ``migrator_findings`` for the formatter."""
    spec_json = to_prompt_json(state.get("migration_spec"))
    manifest_text = _render_manifest(state)
    knowledge_json = to_prompt_json(state.get("knowledge"))
    prior_json = to_prompt_json(state.get("prior_proposed"))
    directives_json = to_prompt_json(state.get("fixer_directives"))
    last_test_json = to_prompt_json(state.get("last_test"))

    user_message = (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        f"{manifest_text}\n\n"
        "Knowledge notes (from prior web-search):\n"
        f"{knowledge_json}\n\n"
        "Prior ProposedPatchBatch (null on first run):\n"
        f"{prior_json}\n\n"
        "Fixer directives (null on first run):\n"
        f"{directives_json}\n\n"
        "Last test snapshot (null before any apply/test):\n"
        f"{last_test_json}\n\n"
        "Follow the Fixer migrator procedure. Call compute_diff with file_path, "
        "old_string, and new_string for each distinct change. Do not use web_search or "
        "fetch_changelog. A downstream builder assembles ProposedPatchBatch from your "
        "compute_diff outputs."
    )

    workspace = StagedWorkspace()
    carried = stage_carry_over(workspace, state.get("carry_over"))
    if carried:
        user_message += (
            "\n\nYour previous round's edits to these files were not applied (the reviewer asked "
            "for changes). They are staged: read_file shows them. Fix what the reviewer asked "
            "(fixer_directives) on top of them:\n" + "\n".join(carried)
        )
    agent = _build_fixer_migrator_agent(workspace)
    invoke_config = _merge_invoke_config(
        config,
        recursion_limit=migrator_recursion_limit(),
    )
    messages = invoke_with_provider_retry(
        lambda: _invoke_migrator_collecting_messages(agent, user_message, invoke_config)
    )
    findings = augment_migrator_findings(collect_migrator_findings(messages), messages)
    findings["staged_files"] = stage_recovered_inline_edits(workspace, findings)
    if state.get("fixer_directives") and not findings.get("essential_tool_outputs"):
        logger.warning(
            "fixer_migrator_agent returned no compute_diff outputs while fixer_directives were set."
        )
    return {"migrator_findings": findings}


def format_batch_node(
    state: FixerGraphState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """Build ``ProposedPatchBatch`` deterministically from migrator ``compute_diff`` outputs."""
    _ = config
    findings = state.get("migrator_findings") or {}
    batch = build_proposed_patch_batch(
        findings,
        wave_id=int(state.get("wave_id", 1)),
        occurrence_manifest=state.get("occurrence_manifest"),
        prior_proposed=state.get("prior_proposed"),
    )
    return {"structured_response": batch}


def _route_after_propose(state: FixerGraphState) -> str:
    findings = state.get("migrator_findings") or {}
    if findings.get("essential_tool_outputs"):
        return "format_batch"
    directives = state.get("fixer_directives")
    pass_n = int(state.get("subgraph_pass", 1))
    max_r = int(state.get("max_subgraph_retries", 1))
    if directives and pass_n < max_r:
        return "retry_propose"
    return "format_batch"


def bump_subgraph_pass_node(state: FixerGraphState) -> dict[str, Any]:
    """Increment subgraph_pass before retrying propose_patches when directives were ignored."""
    return {"subgraph_pass": int(state.get("subgraph_pass", 1)) + 1}


def build_fixer_graph(budget_tracker: BudgetTracker | None = None):
    """Return an uncompiled ``StateGraph`` for the fixer subgraph."""
    _ = budget_tracker
    graph = StateGraph(FixerGraphState)
    graph.add_node("parse_task", parse_fixer_task_node)
    graph.add_node(
        "propose_patches",
        propose_patches_node,
    )
    graph.add_node(
        "format_batch",
        format_batch_node,
    )
    graph.add_node("bump_pass", bump_subgraph_pass_node)

    graph.add_edge(START, "parse_task")
    graph.add_edge("parse_task", "propose_patches")
    graph.add_conditional_edges(
        "propose_patches",
        _route_after_propose,
        {
            "format_batch": "format_batch",
            "retry_propose": "bump_pass",
        },
    )
    graph.add_edge("bump_pass", "propose_patches")
    graph.add_edge("format_batch", END)
    return graph


def compile_fixer_graph(budget_tracker: BudgetTracker | None = None):
    return build_fixer_graph(budget_tracker).compile()
