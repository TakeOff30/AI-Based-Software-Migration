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
from graph.retriever_choice import resolve_code_retriever
from system_prompts import orchestrator_system_prompt_for
from utils.agent_utils import invoke_with_provider_retry
from utils.chat_models import make_chat_model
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
from graph.utils import run_budget_exhaustion_fallback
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
    _HARNESS_REGISTERED = True


def _orchestrator_recursion_limit() -> int:
    return max(24, int(os.getenv("ORCHESTRATOR_RECURSION_LIMIT", "64")))


def _max_resumes() -> int:
    """How often a run that stopped with work pending is nudged to continue."""
    return max(0, int(os.getenv("ORCHESTRATOR_MAX_RESUMES", "2")))


def pending_work(board: Blackboard) -> str | None:
    """The next step the blackboard still calls for, or None when the run is settled.

    The agent loop ends on any assistant message without a tool call, and the
    free endpoints sometimes return an empty one. A patch reviewer `abort` is a
    verdict and is respected; everything else with budget left is unfinished.
    """
    review = board.last_review
    if review is not None and review.batch_decision == "abort":
        return None
    proposed = board.proposed
    if proposed is not None and proposed.patches and (review is None or board.reviewer_rounds == 0):
        return "a proposed patch batch awaits run_patch_reviewer"
    if review is not None and review.batch_decision == "approve" and board.last_apply is None:
        return "an approved batch awaits apply_approved_patches"
    if board.last_apply is not None and board.last_test is None:
        return "applied patches await run_tests_after_apply"
    if board.last_test is not None and not board.last_test.passed:
        return "tests still fail; run_fixer with the failure directives, then review, apply, test"
    if board.manifest is None:
        return "no code review has run yet; start with run_code_reviewer"
    return "no patch has been proposed yet; run_fixer, then run_patch_reviewer, apply and test"


def build_resume_message(board: Blackboard, reason: str) -> str:
    return (
        "Your previous message ended the run without a tool call, but the migration is not "
        f"finished: {reason}. Blackboard: wave={board.wave}, llm_calls={board.llm_calls}, "
        f"fixer_iterations={board.fixer_iterations}, reviewer_rounds={board.reviewer_rounds}, "
        f"last_test_passed={board.last_test.passed if board.last_test else None}. "
        "Continue by calling the next tool now."
    )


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
        "code_reviewer": resolve_code_retriever(),
        "run_tools": [
            "run_code_reviewer",
            "run_web_search",
            "run_fixer",
            "run_patch_reviewer",
            "read_blackboard_status",
            "apply_approved_patches",
            "run_tests_after_apply",
        ],
        "handoff_guidance": (
            "Each run_* subagent tool accepts orchestrator_instructions: a concise brief "
            "with your latest observations, priorities, and what to avoid repeating. "
            "Task JSON is built from the blackboard automatically."
        ),
    }
    return (
        "Run the migration orchestration workflow to completion. "
        "Use run_* tools only — do not use task, read_file, ls, glob, or other filesystem tools. "
        "Always pass orchestrator_instructions on subagent handoffs summarizing current goal, "
        "recent tool results, reviewer/test feedback, and files or APIs to prioritize.\n\n"
        f"{json.dumps(payload, indent=2, default=str)}"
    )


def derive_migration_outcome(board: Blackboard, *, abort_reason: str | None = None) -> MigrationOutcome:
    limits = load_budget_limits()
    review = board.last_review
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
    if (
        tests_passed
        and board.proposed is not None
        and review is not None
        and (
            review.batch_decision == "approve"
            or (review.batch_decision == "revise" and board.review_bypassed)
        )
    ):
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
    reason = "Orchestrator finished without passing tests and approved patch review."
    if review and review.batch_decision == "revise":
        if board.review_bypassed and last_test and not last_test.passed:
            reason = "Patch review requested revise; budget fallback apply ran but tests still failed."
        elif board.review_bypassed:
            reason = "Patch review requested revise; budget fallback apply ran but tests did not pass."
        else:
            reason = "Patch review requested revise; orchestrator stopped."
    elif review and review.batch_decision == "abort":
        reason = review.reviewer_summary or "Patch reviewer aborted."
    elif last_test and not last_test.passed:
        reason = "Tests still failing after apply."
    return MigrationOutcome(
        status="abort",
        tests_passed=tests_passed,
        abort_reason=reason,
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
    retriever = resolve_code_retriever()
    model = make_chat_model(temperature=0.1)
    subagents = [
        build_code_reviewer_subagent(),
        build_web_search_subagent(),
        build_fixer_compiled_subagent(tracker),
        build_patch_reviewer_subagent(),
    ]
    return create_deep_agent(
        model=model,
        tools=build_orchestrator_tools(board, tracker, callbacks=callbacks, retriever=retriever),
        system_prompt=orchestrator_system_prompt_for(retriever),
        subagents=subagents,
        name="migration_orchestrator",
    )


def run_deep_orchestrator_node(state: dict[str, Any]) -> dict[str, Any]:
    """Invoke the deep orchestrator; merge task results; return outcome + blackboard."""
    raw_board = state.get("blackboard")
    if not raw_board:
        raise ValueError("run_deep_orchestrator requires blackboard in state")
    board = Blackboard.model_validate(raw_board)
    tracker = BudgetTracker(board)
    limits = tracker.limits

    if tracker.check_llm_budget():
        outcome = outcome_from_budget_exc(
            BudgetExceeded("llm_calls", limits=limits, board=board)
        )
        return {
            "blackboard": board.model_dump(mode="json"),
            "outcome": outcome.model_dump(mode="json"),
        }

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
        messages: list[Any] = [HumanMessage(content=user_message)]
        resumes = 0
        while True:
            result = invoke_with_provider_retry(
                lambda: agent.invoke({"messages": messages}, started_config)
            )
            messages = list(result.get("messages", []))
            sync_blackboard_from_messages(board, messages)
            if derive_migration_outcome(board).status == "success" or resumes >= _max_resumes():
                break
            reason = pending_work(board)
            if reason is None or tracker.check_llm_budget():
                break
            resumes += 1
            log_write(f"  [deep_orchestrator] RESUME {resumes}/{_max_resumes()}: {reason}")
            messages.append(HumanMessage(content=build_resume_message(board, reason)))
        log_agent_invoke_end("migration_orchestrator", started_at, result)
    except BudgetExceeded as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        run_budget_exhaustion_fallback(board, tracker)
        outcome = derive_migration_outcome(board)
        if outcome.status != "success":
            outcome = outcome_from_budget_exc(exc)
        log_write(format_budget_log_block(board, limits))
        return {
            "blackboard": board.model_dump(mode="json"),
            "outcome": outcome.model_dump(mode="json"),
        }
    except GraphRecursionError as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        run_budget_exhaustion_fallback(board, tracker)
        outcome = derive_migration_outcome(board)
        log_write(format_budget_log_block(board, limits))
        return {
            "blackboard": board.model_dump(mode="json"),
            "outcome": outcome.model_dump(mode="json"),
        }
    except Exception as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        raise

    log_agent_final_response("migration_orchestrator", messages)
    if tracker.check_fixer_budget() is not None:
        run_budget_exhaustion_fallback(board, tracker)
    outcome = derive_migration_outcome(board)
    log_write(format_budget_log_block(board, limits))
    if outcome.status == "abort":
        logger.info("Orchestrator finished: %s", outcome.abort_reason)
    log_pipeline_section("deep_orchestrator", phase="end")

    return {
        "blackboard": board.model_dump(mode="json"),
        "outcome": outcome.model_dump(mode="json"),
    }
