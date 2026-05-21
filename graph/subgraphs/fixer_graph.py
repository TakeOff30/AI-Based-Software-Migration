"""LangGraph fixer subgraph: propose patches → format ``ProposedPatchBatch``."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.types import RunnableConfig

from graph.migrator_findings import collect_migrator_findings, to_prompt_json
from graph.structured_output import coerce_structured_output
from graph.subgraphs.fixer_state import FixerGraphState
from models.patching import ProposedPatchBatch
from system_prompts import fixer_migrator_system_prompt, proposed_patch_formatter_system_prompt
from tools import diff_tools, filesystem, reporting
from utils.agent_utils import make_chat_ollama
from utils.budget_tracker import BudgetTracker

logger = logging.getLogger(__name__)


def _migrator_recursion_limit() -> int:
    return max(12, int(os.getenv("CODE_MIGRATOR_RECURSION_LIMIT", "48")))


def _merge_invoke_config(
    config: RunnableConfig | None,
    *,
    recursion_limit: int,
) -> dict[str, Any]:
    merged: dict[str, Any] = {"recursion_limit": recursion_limit}
    if config:
        for key in ("callbacks", "tags", "metadata", "configurable"):
            if key in config:
                merged[key] = config[key]
    return merged


def fixer_migrator_tools() -> list[StructuredTool]:
    """Fixer migrator: local file context and diff evidence only."""
    return [
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(diff_tools.compute_diff),
        StructuredTool.from_function(reporting.append_report_section),
    ]


def _extract_task_payload(message_text: str) -> dict[str, Any]:
    text = message_text.strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("Fixer task message must contain a JSON payload object.")
    return json.loads(text[start:])


def parse_fixer_task_node(state: FixerGraphState, config: RunnableConfig | None = None) -> dict[str, Any]:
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
        "fixer_directives": payload.get("fixer_directives"),
        "last_test": payload.get("last_test"),
        "wave_id": int(payload.get("wave_id", 1)),
        "subgraph_pass": 1,
        "max_subgraph_retries": max_retries,
    }


def _build_fixer_migrator_agent():
    return create_agent(
        model=make_chat_ollama(temperature=0.1),
        tools=fixer_migrator_tools(),
        system_prompt=fixer_migrator_system_prompt,
        name="fixer_migrator_agent",
    )


def propose_patches_node(
    state: FixerGraphState,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """ReAct migrator pass; stores ``migrator_findings`` for the formatter."""
    spec_json = to_prompt_json(state.get("migration_spec"))
    manifest_json = to_prompt_json(state.get("occurrence_manifest"))
    knowledge_json = to_prompt_json(state.get("knowledge"))
    prior_json = to_prompt_json(state.get("prior_proposed"))
    directives_json = to_prompt_json(state.get("fixer_directives"))
    last_test_json = to_prompt_json(state.get("last_test"))

    user_message = (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        "OccurrenceManifest:\n"
        f"{manifest_json}\n\n"
        "Knowledge notes (from prior web-search):\n"
        f"{knowledge_json}\n\n"
        "Prior ProposedPatchBatch (null on first run):\n"
        f"{prior_json}\n\n"
        "Fixer directives (null on first run):\n"
        f"{directives_json}\n\n"
        "Last test snapshot (null before any apply/test):\n"
        f"{last_test_json}\n\n"
        "Follow the Fixer migrator procedure. Invoke compute_diff once per file that "
        "needs a code edit per the manifest and directives. Do not use web_search or "
        "fetch_changelog. The downstream formatter produces ProposedPatchBatch."
    )

    agent = _build_fixer_migrator_agent()
    invoke_config = _merge_invoke_config(
        config,
        recursion_limit=_migrator_recursion_limit(),
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": user_message}]},
        invoke_config,
    )

    messages: list[BaseMessage] = result.get("messages", [])
    findings = collect_migrator_findings(messages)
    if state.get("fixer_directives") and not findings.get("essential_tool_outputs"):
        logger.warning(
            "fixer_migrator_agent returned no compute_diff outputs while fixer_directives were set."
        )
    return {"migrator_findings": findings}


def format_batch_node(
    state: FixerGraphState,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """Coerce migrator findings into ``ProposedPatchBatch`` and set ``structured_response``."""
    findings = state.get("migrator_findings") or {}
    model = make_chat_ollama(temperature=0.1)
    invoke_config = _merge_invoke_config(
        config,
        recursion_limit=_migrator_recursion_limit(),
    )
    batch = coerce_structured_output(
        model=model,
        schema=ProposedPatchBatch,
        system_prompt=proposed_patch_formatter_system_prompt,
        findings={
            **findings,
            "wave_id": state.get("wave_id", 1),
            "prior_proposed": state.get("prior_proposed"),
        },
        formatter_name="proposed_patch_formatter_agent",
        invoke_config=invoke_config,
    )
    batch = batch.model_copy(update={"wave_id": int(state.get("wave_id", batch.wave_id))})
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
