"""Deep Agents orchestrator node and agent factory."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from deepagents import create_deep_agent
from deepagents.profiles.harness.harness_profiles import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)
from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError

from langchain_core.callbacks import BaseCallbackHandler

from graph.blackboard_sync import sync_blackboard_from_messages
from graph.orchestrator_tools import build_orchestrator_tools
from graph.subagents.code_reviewer import build_code_reviewer_subagent
from graph.subagents.fixer import build_fixer_compiled_subagent
from graph.subagents.patch_reviewer import build_patch_reviewer_subagent
from graph.subagents.web_search import build_web_search_subagent
from models import Blackboard, MigrationOutcome
from system_prompts import orchestrator_system_prompt
from utils.agent_utils import make_chat_ollama
from utils.budget_tracker import (
    BudgetExceeded,
    BudgetTracker,
    format_budget_log_block,
    load_budget_limits,
    outcome_from_budget_exc,
)
from utils import (
    log_agent_final_response,
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
    log_pipeline_section,
    log_write,
)
from graph.utils import apply_and_test_proposed_batch
from utils.pipeline_callbacks import build_pipeline_callbacks

logger = logging.getLogger(__name__)

_MIGRATION_HARNESS_KEY = "migration-pipeline"


_HARNESS_REGISTERED = False


def _register_migration_harness() -> None:
    global _HARNESS_REGISTERED
    if _HARNESS_REGISTERED:
        return
    profile = HarnessProfile(
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
        excluded_tools=frozenset(
            {
                "write_todos",
                "write_file",
                "edit_file",
                "execute",
                "task",
                "read_file",
                "list_files",
                "grep_pattern",
                "glob",
                "ls",
                "get_imports",
                "parse_ast_calls",
            }
        ),
    )
    register_harness_profile(_MIGRATION_HARNESS_KEY, profile)
    register_harness_profile("ollama", profile)
    register_harness_profile("openai", profile)
    register_harness_profile("openrouter", profile)
    model = os.getenv("MODEL", "").strip()
    if model and ":" not in model:
        register_harness_profile(f"openai:{model}", profile)
    _HARNESS_REGISTERED = True


def _orchestrator_recursion_limit() -> int:
    return max(24, int(os.getenv("ORCHESTRATOR_RECURSION_LIMIT", "64")))


def build_orchestrator_initial_message(board: Blackboard) -> str:
    """Seed prompt with spec summary; run_* tools build task JSON and accept orchestrator instructions."""
    spec = board.spec
    payload = {
        "migration_spec_summary": {
            "target_repo_path": str(spec.target_repo_path),
            "changed_packages": sorted(spec.sbom_diff.all_changed_packages),
            "max_retries": spec.max_retries,
        },
        "baseline_passed": board.baseline.passed if board.baseline else None,
        "baseline_summary": (
            {
                "passed": board.baseline.passed,
                "status": board.baseline.status,
                "failure_kind": board.baseline.failure_kind,
                "output_tail": (board.baseline.raw_output_tail or "")[-1500:],
            }
            if board.baseline
            else None
        ),
        "completion_gate": {
            "when_stopping": {"last_test_passed": True},
            "note": (
                "run_fixer auto-applies patches and runs tests. Passing tests do not force "
                "termination — you may call run_patch_reviewer for precision optimization "
                "before stopping. If you stop with last_test_passed true, migration succeeds."
            ),
        },
        "run_tools": [
            "run_code_reviewer",
            "run_web_search",
            "run_fixer",
            "run_patch_reviewer",
            "read_blackboard_status",
        ],
        "handoff_guidance": (
            "Each run_* subagent tool accepts orchestrator_instructions: a concise brief "
            "with your latest observations, priorities, and what to avoid repeating. "
            "Task JSON is built from the blackboard automatically."
        ),
    }
    sections: list[str] = []
    if spec.task_prompt and spec.task_prompt.strip():
        sections.append(spec.task_prompt.strip())
    sections.append(
        "Run the migration orchestration workflow to completion. "
        "Use run_* tools only — do not use task, read_file, ls, glob, or other filesystem tools. "
        "Always pass orchestrator_instructions on subagent handoffs summarizing current goal, "
        "recent tool results, reviewer/test feedback, and files or APIs to prioritize."
    )
    sections.append(json.dumps(payload, indent=2, default=str))
    return "\n\n".join(sections)


def _tests_green_on_board(board: Blackboard) -> bool:
    return bool(board.last_test and board.last_test.passed)


def _needs_deterministic_finish(board: Blackboard) -> bool:
    if board.proposed is None or not board.proposed.patches:
        return False
    return not _tests_green_on_board(board)


def run_deterministic_finish_hook(board: Blackboard, _tracker: BudgetTracker) -> bool:
    """
    When proposed patches exist and tests are not green, apply the current batch
    and run migration tests without relying on the orchestrator LLM.
    """
    if not _needs_deterministic_finish(board):
        return False

    log_write(
        "  [deep_orchestrator] DETERMINISTIC finish: pending patches, tests not green"
    )
    chain = apply_and_test_proposed_batch(board)
    log_write(
        "  [deep_orchestrator] DETERMINISTIC finish: "
        f"applied={chain.get('applied', 0)} failed={chain.get('failed', 0)} "
        f"tests passed={chain.get('tests_passed')}"
    )
    return True


def derive_migration_outcome(board: Blackboard, *, abort_reason: str | None = None) -> MigrationOutcome:
    limits = load_budget_limits()
    last_test = board.last_test
    tests_passed = bool(last_test and last_test.passed)
    if abort_reason:
        return MigrationOutcome(
            status="abort",
            tests_passed=tests_passed,
            abort_reason=abort_reason,
            wave=board.wave,
            reviewer_rounds=board.reviewer_rounds,
            fixer_iterations=board.fixer_iterations,
            llm_calls=board.llm_calls,
            llm_calls_limit=limits.llm_calls_limit,
            fixer_iterations_limit=limits.fixer_iterations_limit,
            test_summary=last_test.raw_output_tail[:500] if last_test else None,
        )
    if tests_passed:
        return MigrationOutcome(
            status="success",
            tests_passed=True,
            wave=board.wave,
            reviewer_rounds=board.reviewer_rounds,
            fixer_iterations=board.fixer_iterations,
            llm_calls=board.llm_calls,
            llm_calls_limit=limits.llm_calls_limit,
            fixer_iterations_limit=limits.fixer_iterations_limit,
            test_summary=last_test.raw_output_tail[:500] if last_test else None,
        )
    return MigrationOutcome(
        status="abort",
        tests_passed=False,
        abort_reason="Tests still failing after apply.",
        wave=board.wave,
        reviewer_rounds=board.reviewer_rounds,
        fixer_iterations=board.fixer_iterations,
        llm_calls=board.llm_calls,
        llm_calls_limit=limits.llm_calls_limit,
        fixer_iterations_limit=limits.fixer_iterations_limit,
        test_summary=last_test.raw_output_tail[:500] if last_test else None,
    )


def build_orchestrator_agent(
    board: Blackboard,
    tracker: BudgetTracker,
    callbacks: list[BaseCallbackHandler] | None = None,
):
    """Create a per-run deep agent with subagents and orchestrator tools."""
    _register_migration_harness()
    model = make_chat_ollama(temperature=0.1)
    subagents = [
        build_code_reviewer_subagent(),
        build_web_search_subagent(),
        build_fixer_compiled_subagent(tracker),
        build_patch_reviewer_subagent(),
    ]
    return create_deep_agent(
        model=model,
        tools=build_orchestrator_tools(board, tracker, callbacks=callbacks),
        system_prompt=orchestrator_system_prompt,
        subagents=subagents,
        name="migration_orchestrator",
    )


def _finalize_orchestrator_run(
    board: Blackboard,
    tracker: BudgetTracker,
    limits: Any,
) -> dict[str, Any]:
    run_deterministic_finish_hook(board, tracker)
    outcome = derive_migration_outcome(board)
    log_write(format_budget_log_block(board, limits))
    return {
        "blackboard": board.model_dump(mode="json"),
        "outcome": outcome.model_dump(mode="json"),
    }


def run_deep_orchestrator_node(state: dict[str, Any]) -> dict[str, Any]:
    """Invoke the deep orchestrator; merge task results; return outcome + blackboard."""
    raw_board = state.get("blackboard")
    if not raw_board:
        raise ValueError("run_deep_orchestrator requires blackboard in state")
    board = Blackboard.model_validate(raw_board)
    tracker = BudgetTracker(board)
    limits = tracker.limits

    if tracker.check_llm_budget():
        result = _finalize_orchestrator_run(board, tracker, limits)
        if result["outcome"]["status"] != "success":
            result["outcome"] = outcome_from_budget_exc(
                BudgetExceeded("llm_calls", limits=limits, board=board)
            ).model_dump(mode="json")
        return result

    callbacks = build_pipeline_callbacks(budget_tracker=tracker)
    agent = build_orchestrator_agent(board, tracker, callbacks=callbacks)
    user_message = build_orchestrator_initial_message(board)
    log_pipeline_section("deep_orchestrator", phase="start")
    log_write("  [deep_orchestrator] Starting migration orchestrator agent...")
    started_config: dict[str, Any] = {
        "recursion_limit": _orchestrator_recursion_limit(),
        "callbacks": callbacks,
        "metadata": {
            "run_name": "migration_orchestrator",
            "lc_agent_name": "migration_orchestrator",
        },
        "configurable": {
            "budget_tracker": tracker,
            "blackboard": board,
        },
    }

    started_at = log_agent_invoke_start(
        "migration_orchestrator",
        {"user_message_chars": len(user_message)},
    )
    try:
        result = agent.invoke(
            {"messages": [HumanMessage(content=user_message)]},
            started_config,
        )
        log_agent_invoke_end("migration_orchestrator", started_at, result)
    except BudgetExceeded as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        finalized = _finalize_orchestrator_run(board, tracker, limits)
        if finalized["outcome"]["status"] != "success":
            finalized["outcome"] = outcome_from_budget_exc(exc).model_dump(mode="json")
        return finalized
    except GraphRecursionError as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        return _finalize_orchestrator_run(board, tracker, limits)
    except Exception as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        raise

    messages = result.get("messages", [])
    sync_blackboard_from_messages(board, messages)
    last_test_passed = board.last_test.passed if board.last_test else None
    log_agent_final_response(
        "migration_orchestrator",
        messages,
        last_test_passed=last_test_passed,
    )
    finalized = _finalize_orchestrator_run(board, tracker, limits)
    if finalized["outcome"]["status"] == "abort":
        logger.info("Orchestrator finished: %s", finalized["outcome"].get("abort_reason"))
    log_pipeline_section("deep_orchestrator", phase="end")
    return finalized
