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
    AGENT_TEMPERATURE,
    DEFAULT_SUBAGENT_NUM_PREDICT,
    close_dangling_tool_calls,
    message_text,
    extract_first_json_object,
    invoke_with_provider_retry,
    is_recoverable_llm_tool_call_error,
    make_chat_model,
    sanitize_llm_error_for_repair,
    stream_agent_to_completion,
)
from utils.agent_middleware import ModelCallCap, RepeatedFailingCallGuard, TransientModelRetry
from utils.budget_tracker import BudgetTracker
from utils.unified_diff import apply_unified_diff

logger = logging.getLogger(__name__)


def fixer_num_predict() -> int | None:
    """Max generated tokens for fixer migrator LLM calls (``FIXER_NUM_PREDICT``)."""
    raw = os.getenv("FIXER_NUM_PREDICT", str(DEFAULT_SUBAGENT_NUM_PREDICT)).strip()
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
    """Fixer migrator, one round: listing, budgeted windowed reads and edits on a staged copy."""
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
        "edited_windows": payload.get("edited_windows") or [],
        "fixer_directives": payload.get("fixer_directives"),
        "last_test": payload.get("last_test"),
        "baseline": payload.get("baseline"),
        "orchestrator_instructions": (payload.get("orchestrator_instructions") or "").strip() or None,
        "wave_id": int(payload.get("wave_id", 1)),
        "subgraph_pass": 1,
        "max_subgraph_retries": max_retries,
        "round_call_cap": payload.get("round_call_cap"),
        "round_calls_used": 0,
        "round_cap_hit": False,
    }


def _build_fixer_migrator_agent(workspace: StagedWorkspace, cap: ModelCallCap | None = None):
    return create_agent(
        model=make_chat_model(
            temperature=AGENT_TEMPERATURE,
            num_predict=fixer_num_predict(),
        ),
        tools=fixer_migrator_tools(workspace),
        system_prompt=fixer_migrator_system_prompt,
        middleware=[TransientModelRetry(), RepeatedFailingCallGuard(), *([cap] if cap is not None else [])],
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


#: Model calls of a capped round kept for the repair turn; with no call cap, the calls the repair turn may make.
ROUND_CAP_HELD_BACK = 6

_STEP_CAP_REPAIR_MESSAGE = (
    "Your step budget for this pass is spent. Do not read or list more files: call compute_diff now "
    "for each change the failing tests and the manifest require, using what you have already read. "
    "Send several compute_diff calls in one turn: only a few turns are left."
)


def undefined_names_note(prior_proposed: dict[str, Any] | None) -> str:
    """The previous round's undefined names, for the top of this round's task.

    Told in a new round, not by continuing the old one: on nanobot pilot 3 the continued round
    resent ~180k tokens of failed edits on each of 106 calls (23.6M tokens).
    """
    found = (prior_proposed or {}).get("undefined_names") or {}
    if not found:
        return ""
    listed = "; ".join(
        f"{path}: " + ", ".join(f"{name} (line {line})" for name, line in names.items()) for path, names in found.items()
    )
    return (
        f"The previous round's edits use names that nothing defines: {listed}. Each one raises NameError "
        "when that line runs, and the tests may never reach it. Define or import each name, or use the "
        "right one.\n\n"
    )


def repair_recursion_limit(agent: Any) -> int:
    """Graph steps for ``ROUND_CAP_HELD_BACK`` model calls, so the call cap ends the repair turn, not the step limit.

    One call passes the model node, the tools node and each middleware hook node (4 for the fixer):
    a fixed limit of 12 stopped the repair after 3 of its 6 calls on every dolphinscheduler pilot.
    """
    steps_per_call = sum(1 for name in agent.nodes if not name.startswith("__"))
    return steps_per_call * ROUND_CAP_HELD_BACK + 1


def _invoke_migrator_collecting_messages(
    agent: Any,
    user_message: str,
    invoke_config: dict[str, Any],
    *,
    cap: ModelCallCap | None = None,
) -> list[BaseMessage]:
    """Full message state of the run, so every ``compute_diff`` tool result is kept.

    A pass the step cap or the round's call cap stops before any edit continues for one short turn
    on its own conversation: a fresh retry pass started from the bare task and read the same files
    again (Gemini 3.8 Flash: five passes of ~20 reads on one task, never an edit). A pass the call
    cap stops after an edit ends there.

    An empty final reply is not a decision to stop: a reasoning model can spend a whole call
    thinking and be cut off at the output limit. The conversation then continues, without the
    empty reply, a bounded number of times.
    """
    inputs = {"messages": [{"role": "user", "content": user_message}]}
    run = stream_agent_to_completion(agent, inputs, invoke_config, agent_name="fixer_migrator_agent")
    messages = run.state.get("messages") or []
    capped = cap is not None and cap.hit
    if (run.recursion_limit_hit or capped) and not collect_migrator_findings(messages)["essential_tool_outputs"]:
        if cap is not None:
            cap.repairing = True
        repair_inputs = {
            "messages": [*close_dangling_tool_calls(messages), HumanMessage(content=_STEP_CAP_REPAIR_MESSAGE)]
        }
        repair_config = {**invoke_config, "recursion_limit": repair_recursion_limit(agent)}
        repair = stream_agent_to_completion(agent, repair_inputs, repair_config, agent_name="fixer_migrator_agent")
        return repair.state.get("messages") or repair_inputs["messages"]
    if capped:
        return messages
    for attempt in range(fixer_empty_reply_retries()):
        if not _ends_with_empty_reply(messages):
            break
        logger.warning("fixer_migrator_agent ended with an empty reply; continuing (%d)", attempt + 1)
        continued = stream_agent_to_completion(
            agent,
            {"messages": [*messages[:-1], HumanMessage(content=EMPTY_REPLY_NUDGE)]},
            invoke_config,
            agent_name="fixer_migrator_agent",
        )
        messages = continued.state.get("messages") or messages
    return messages


def _failing_test_run(state: FixerGraphState) -> dict[str, Any] | None:
    """The latest failing run: ``last_test`` after a patch was tested, else the baseline."""
    run = state.get("last_test") or state.get("baseline")
    if isinstance(run, dict) and not run.get("passed"):
        return run
    return None


def _render_manifest(state: FixerGraphState) -> str:
    """One line per file and member with its api_status; `*` marks members the failures name."""
    raw = state.get("occurrence_manifest")
    manifest = OccurrenceManifest.model_validate(raw) if isinstance(raw, dict) else raw
    spec = state.get("migration_spec") or {}
    root = Path(str(spec.get("target_repo_path") or "."))
    run = _failing_test_run(state) or {}
    failures = [*((run.get("oracle") or {}).get("failures") or []), *(run.get("failures") or [])]
    error_text = "\n".join(
        part for part in (
            str(state.get("fixer_directives") or ""),
            str(run.get("output_tail") or ""),
            *(str(failure.get("error_message") or "") for failure in failures),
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
        if workspace.stage(str(path), content):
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


_TOOL_CALL_REPAIR_ATTEMPTS = 2


def _invoke_migrator_with_tool_call_repair(
    agent: Any,
    user_message: str,
    invoke_config: dict[str, Any],
    cap: ModelCallCap | None = None,
) -> list[BaseMessage]:
    """Run the migrator; when the provider cannot parse a tool call, run it again with the error.

    gpt-oss put prose before a tool call's JSON and Ollama rejected the turn; without a retry the
    whole fixer handoff failed. An unchanged retry would replay the same turn at temperature 0,
    so the retry message names the error.
    """
    message, repairs = user_message, 0
    while True:
        try:
            return invoke_with_provider_retry(
                lambda: _invoke_migrator_collecting_messages(agent, message, invoke_config, cap=cap)
            )
        except Exception as exc:
            repairs += 1
            if repairs > _TOOL_CALL_REPAIR_ATTEMPTS or not is_recoverable_llm_tool_call_error(exc):
                raise
            logger.warning("fixer tool call could not be parsed; retrying (%d): %s", repairs, exc)
            message = (
                f"{user_message}\n\nYour previous attempt's tool call could not be parsed by the provider:\n"
                f"{sanitize_llm_error_for_repair(exc)}\nEmit each tool call with its arguments as valid "
                "JSON only, with no text before or after them."
            )


def _retry_note(state: FixerGraphState) -> str:
    """Feedback for a retry pass. At temperature 0 an unchanged message replays the pass that
    just failed: qwen's fixer repeated the same 27,735-token turn without an edit three times."""
    pass_n = int(state.get("subgraph_pass", 1))
    if pass_n <= 1:
        return ""
    return (
        f"Retry (pass {pass_n} of {int(state.get('max_subgraph_retries', pass_n))}): the previous pass on this "
        "wave ended without a successful compute_diff. Do not repeat it: the inputs below already name "
        "the failing code, so read only what you still need and propose the edits with compute_diff now, "
        "keeping your reasoning short.\n\n"
    )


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
    baseline_json = to_prompt_json(state.get("baseline"))
    instructions = state.get("orchestrator_instructions")
    instructions_text = (
        f"Orchestrator instructions (follow these first):\n{instructions}\n\n" if instructions else ""
    )

    user_message = (
        f"{_retry_note(state)}"
        f"{undefined_names_note(state.get('prior_proposed'))}"
        f"{instructions_text}"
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
        "Baseline test run before any patch (null once last_test is set):\n"
        f"{baseline_json}\n\n"
        "Follow the Fixer migrator procedure. Call compute_diff with file_path, "
        "old_string, and new_string for each distinct change. Do not use web_search or "
        "fetch_changelog. A downstream builder assembles ProposedPatchBatch from your "
        "compute_diff outputs."
    )

    cap = _round_cap(state)
    if cap is not None:
        user_message = (
            f"Call budget: this round may make at most {cap.limit} more model calls (each of your turns is one). "
            "Read what the failures and the manifest point to, then make every edit with compute_diff; "
            "send independent reads and edits together in one turn.\n\n" + user_message
        )
    workspace = StagedWorkspace(state["migration_spec"]["target_repo_path"])
    carried = stage_carry_over(workspace, state.get("carry_over"))
    windows = state.get("edited_windows") or []
    if windows:
        for window in windows:
            workspace.mark_read(window["file_path"], window["start_line"], window["end_line"])
        user_message += (
            "\n\nThe lines your previous round edited, as the files are now (they count as read; read_file "
            "answers a repeat with a note):\n"
            + "\n\n".join(f"## {w['file_path']} lines {w['start_line']}-{w['end_line']}\n{w['content']}" for w in windows)
        )
    if carried:
        user_message += (
            "\n\nYour previous round's edits to these files were not applied (the reviewer asked "
            "for changes). They are staged: read_file shows them. Fix what the reviewer asked "
            "(fixer_directives) on top of them:\n" + "\n".join(carried)
        )
    agent = _build_fixer_migrator_agent(workspace, cap)
    invoke_config = _merge_invoke_config(
        config,
        recursion_limit=migrator_recursion_limit(),
    )
    messages = _invoke_migrator_with_tool_call_repair(agent, user_message, invoke_config, cap)
    findings = augment_migrator_findings(collect_migrator_findings(messages), messages)
    findings["staged_files"] = stage_recovered_inline_edits(workspace, findings)
    findings["undefined_names"] = workspace.added_undefined_names(state["migration_spec"].get("source_repo_path"))
    ignored = _ignored_failure_signal(state)
    if ignored and not findings.get("essential_tool_outputs"):
        logger.warning(
            "fixer_migrator_agent returned no compute_diff outputs while %s was set.", ignored
        )
    update: dict[str, Any] = {"migrator_findings": findings}
    if cap is not None:
        update["round_calls_used"] = int(state.get("round_calls_used") or 0) + cap.calls
        update["round_cap_hit"] = cap.hit
    return update


def _round_cap(state: FixerGraphState) -> ModelCallCap | None:
    """This pass's share of the round's call cap: what earlier passes of the round left."""
    limit = state.get("round_call_cap")
    if not limit:
        return None
    remaining = max(int(limit) - int(state.get("round_calls_used") or 0), 1)
    return ModelCallCap(remaining, held_back=ROUND_CAP_HELD_BACK)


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
    return {"structured_response": batch.model_copy(update={"undefined_names": findings.get("undefined_names") or {}})}


def _ignored_failure_signal(state: FixerGraphState) -> str | None:
    """Name of the failure signal that demands edits; instructions alone never do."""
    if state.get("fixer_directives"):
        return "fixer_directives"
    if _failing_test_run(state) is not None:
        return "last_test" if state.get("last_test") else "baseline"
    return None


def _route_after_propose(state: FixerGraphState) -> str:
    findings = state.get("migrator_findings") or {}
    if findings.get("essential_tool_outputs") or state.get("round_cap_hit"):
        return "format_batch"
    pass_n = int(state.get("subgraph_pass", 1))
    max_r = int(state.get("max_subgraph_retries", 1))
    if _ignored_failure_signal(state) and pass_n < max_r:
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
