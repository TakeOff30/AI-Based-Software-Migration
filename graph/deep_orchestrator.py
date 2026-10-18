"""Deep Agents orchestrator node and agent factory."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

from deepagents import create_deep_agent
from deepagents.profiles.harness.harness_profiles import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError

from langchain_core.callbacks import BaseCallbackHandler

from graph.blackboard_sync import sync_blackboard_from_messages
from graph.orchestrator_tools import build_orchestrator_tools
from graph.subagents.fixer import build_fixer_compiled_subagent
from graph.subagents.patch_reviewer import build_patch_reviewer_subagent
from graph.subagents.web_search import build_web_search_subagent
from models import Blackboard, MigrationOutcome
from system_prompts import orchestrator_system_prompt
from utils.agent_middleware import OfferedTools, OwnSystemPrompt, TransientModelRetry
from utils.agent_utils import (
    AGENT_TEMPERATURE,
    DEFAULT_SUBAGENT_NUM_PREDICT,
    invoke_with_provider_retry,
    is_recoverable_llm_tool_call_error,
    make_chat_model,
    tool_call_repair_human_message,
)
from utils.budget_tracker import (
    BudgetExceeded,
    BudgetLimits,
    BudgetTracker,
    NoProgress,
    format_budget_log_block,
    load_budget_limits,
    outcome_from_budget_exc,
    test_summary,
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
                "grep",
                "glob",
                "ls",
                "get_imports",
                "parse_ast_calls",
            }
        ),
    )
    register_harness_profile(_MIGRATION_HARNESS_KEY, profile)
    # Keyed by the provider deepagents reads off the model: make_chat_model builds
    # ChatOllama ("ollama"), ChatOpenAI for OpenRouter and vLLM ("openai") or
    # ChatGoogleGenerativeAI for Gemini ("google_genai").
    for provider in ("ollama", "openai", "google_genai"):
        register_harness_profile(provider, profile)
    _HARNESS_REGISTERED = True


def orchestrator_recursion_limit() -> int:
    return max(24, int(os.getenv("ORCHESTRATOR_RECURSION_LIMIT", "64")))


def orchestrator_tool_call_repair_attempts() -> int:
    """Extra orchestrator invoke retries after provider-side malformed tool-call errors."""
    return max(0, int(os.getenv("ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS", "2")))


def _invoke_orchestrator_with_tool_call_repair(
    agent: Any,
    messages: list[Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Invoke the deep orchestrator on `messages`; retry recoverable tool-call parse errors.

    Transient provider rejections (429, 502) are retried underneath; a provider that
    rejects the model's tool-call JSON gets a repair turn appended instead. `messages`
    is the conversation so far, so a resumed run keeps its history.
    """
    messages = list(messages)
    max_repairs = orchestrator_tool_call_repair_attempts()
    last_exc: Exception | None = None

    for attempt in range(max_repairs + 1):
        try:
            return invoke_with_provider_retry(lambda: agent.invoke({"messages": messages}, config))
        except (BudgetExceeded, GraphRecursionError):
            raise
        except Exception as exc:
            last_exc = exc
            if attempt >= max_repairs or not is_recoverable_llm_tool_call_error(exc):
                raise
            logger.warning(
                "migration_orchestrator tool-call repair attempt %s/%s: %s",
                attempt + 1,
                max_repairs,
                type(exc).__name__,
            )
            log_write(
                "  [deep_orchestrator] Tool-call rejected by provider; "
                f"repair attempt {attempt + 1}/{max_repairs}..."
            )
            messages.append(tool_call_repair_human_message(exc))

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("orchestrator invoke ended without result or exception")


def _baseline_failure_summary(board: Blackboard) -> dict[str, Any] | None:
    baseline = board.baseline
    if baseline is None or baseline.passed:
        return None
    failures: list[dict[str, Any]] = []
    for item in baseline.failures[:5]:
        failures.append(
            {
                "file_path": item.file_path,
                "line_number": item.line_number,
                "error_type": item.error_type,
                "error_message": item.error_message[:300],
                "test_id": item.test_id,
            }
        )
    tail = (baseline.feedback_tail or baseline.raw_output_tail).strip()
    summary: dict[str, Any] = {"failure_kind": baseline.failure_kind}
    if baseline.oracle is not None:
        summary["oracle"] = {
            "passed": baseline.oracle.passed,
            "failed": baseline.oracle.failed,
            "failing_ids": baseline.oracle.failing_ids,
        }
    return {
        **summary,
        "failed_tests": baseline.failed_tests,
        "collection_errors": baseline.collection_errors,
        "failures": failures,
        "output_tail": tail[-800:] if tail else None,
    }

def orchestrator_num_predict() -> int | None:
    """Max generated tokens for orchestrator LLM calls (``ORCHESTRATOR_NUM_PREDICT``)."""
    raw = os.getenv("ORCHESTRATOR_NUM_PREDICT", str(DEFAULT_SUBAGENT_NUM_PREDICT)).strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    return int(raw)


def max_resumes() -> int:
    """How often a run that stopped with work pending is nudged to continue."""
    return max(0, int(os.getenv("ORCHESTRATOR_MAX_RESUMES", "2")))


def pending_work(board: Blackboard) -> str | None:
    """The next step the blackboard still calls for, or None when the run is settled.

    The agent loop ends on any assistant message without a tool call, and the
    free endpoints sometimes return an empty one. A patch reviewer `abort` is a
    verdict and is respected; everything else with budget left is unfinished.
    """
    review = board.last_review
    if (review is not None and review.batch_decision == "abort") or board.stop_reason:
        return None
    proposed = board.proposed
    if proposed is not None and proposed.patches and (review is None or board.reviewer_rounds == 0):
        return "a proposed patch batch awaits run_patch_reviewer, which applies and tests on approval"
    if board.last_apply is not None and any(r.status == "rejected" for r in board.last_apply.results):
        return (
            "the test-edit gate refused or reverted test file edits (see test_edit_gate); "
            "run_fixer with the reasons, then run_patch_reviewer"
        )
    if board.last_test is not None and not board.last_test.passed:
        return "tests still fail; run_fixer with the failure directives, then run_patch_reviewer"
    if board.remaining_removed:
        return (
            f"{board.remaining_removed} removed member(s) are still used after the last apply; "
            "run_fixer with them, then run_patch_reviewer"
        )
    if board.nonexistent_target_members:
        return (
            f"the code uses {len(board.nonexistent_target_members)} target-library member(s) the installed "
            "version does not have; run_fixer with them, then run_patch_reviewer"
        )
    if board.manifest is None:
        return "no code review has run yet; start with run_code_reviewer"
    return "no patch has been validated yet; run_fixer, then run_patch_reviewer"


def build_resume_message(board: Blackboard, reason: str) -> str:
    return (
        "Your previous message ended the run without a tool call, but the migration is not "
        f"finished: {reason}. Blackboard: wave={board.wave}, llm_calls={board.llm_calls}, "
        f"fixer_iterations={board.fixer_iterations}, reviewer_rounds={board.reviewer_rounds}, "
        f"last_test_passed={board.last_test.passed if board.last_test else None}. "
        "Continue by calling the next tool now."
    )


def _substitution_task(spec) -> dict[str, Any]:
    """The developer's replacement decision, stated to the orchestrator for a substitution.

    Only what the code must move to: the replaced and the replacing libraries, and the packages the
    replacement makes direct dependencies. The transitive additions and removals of the SBOM diff (33
    packages for dspy) are no task. A version upgrade adds nothing, so its message stays as before.
    """
    if spec.migration_type != "substitution":
        return {}
    return {
        "migration_task": {
            "type": "substitution",
            "replace": list(spec.source_libraries),
            "with": list(spec.target_libraries),
            "target_versions": spec.target_library_versions(),
            "now_direct": dict(spec.sbom_diff.promoted),
        }
    }


def _target_library(board: Blackboard) -> dict[str, Any]:
    """Import roots and public surface of the target libraries as installed in the test environment."""
    if not board.target_libraries and not board.target_inspection_note:
        return {}
    section: dict[str, Any] = {
        "import_roots": {library.distribution: library.import_roots for library in board.target_libraries},
        "surface": "\n\n".join(library.summary for library in board.target_libraries),
    }
    if board.target_packages_dir:
        section["installed_files"] = (
            "The fixer and the patch reviewer can list, read and grep the installed target libraries' files "
            "(read-only). The fixer task carries a longer surface listing."
        )
    if board.target_inspection_note:
        section["note"] = board.target_inspection_note
    return {"target_library": section}


def _import_statement(board: Blackboard, libraries: list[str]) -> str:
    roots = {library.distribution: library.import_roots for library in board.target_libraries}
    return ", ".join(
        f"{name} (import {', '.join(roots[name])})" if roots.get(name) else name for name in libraries
    )


def build_orchestrator_initial_message(board: Blackboard, limits: BudgetLimits | None = None) -> str:
    """Seed prompt with spec summary and budget; run_* tools build task JSON and accept orchestrator instructions."""
    spec = board.spec
    summary: dict[str, Any] = {"target_repo_path": str(spec.target_repo_path)}
    if spec.migration_type != "substitution":
        summary["changed_packages"] = sorted(spec.sbom_diff.all_changed_packages)
    payload = {
        "migration_spec_summary": summary,
        "budget": BudgetTracker(board, limits or load_budget_limits()).status(),
        **_substitution_task(spec),
        **_target_library(board),
        "baseline_passed": board.baseline.passed if board.baseline else None,
        "baseline_failures": _baseline_failure_summary(board),
        "run_tools": [
            "run_code_reviewer",
            "run_web_search",
            "run_fixer",
            "run_patch_reviewer",
            "read_blackboard_status",
        ],
        "validation_guidance": (
            "run_patch_reviewer reviews proposed patches and, on approval, automatically applies "
            "them, re-scans the patched tree and runs tests before returning. Use the returned "
            "passed/summary/next_action fields and validation.rescan.remaining_removed to decide "
            "the next step — do not run tests yourself."
        ),
        "budget_guidance": (
            "Every run_* result carries `budget`. A fixer round is capped at next_fixer_round_cap calls; "
            "run_fixer is refused when only the reserve for one patch review is left, and the run stops "
            "after no_progress_rounds test rounds in a row that improve nothing (oracle or project passes, "
            "collection errors, outgoing-library uses left)."
        ),
        "handoff_guidance": (
            "Each run_* subagent tool accepts orchestrator_instructions: a thorough brief with "
            "your latest observations, baseline failure locations, reviewer/test feedback, files "
            "and APIs to prioritize, and what to avoid repeating. Task JSON is built from the "
            "blackboard automatically."
        ),
    }
    task = payload.get("migration_task")
    statement = f"Replace {', '.join(task['replace'])} with {_import_statement(board, task['with'])}. " if task else ""
    return (
        statement
        + "Run the migration orchestration workflow to completion. "
        "Use run_* tools only — do not use task, read_file, ls, glob, or other filesystem tools. "
        "Always pass orchestrator_instructions on subagent handoffs with enough detail for the "
        "subagent to act: current goal, recent tool results, baseline failure locations, "
        "reviewer/test feedback, and files or APIs to prioritize.\n\n"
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
            input_tokens=board.input_tokens,
            output_tokens=board.output_tokens,
            llm_calls_limit=limits.llm_calls_limit,
            fixer_iterations_limit=limits.fixer_iterations_limit,
            test_summary=test_summary(board),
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
            input_tokens=board.input_tokens,
            output_tokens=board.output_tokens,
            llm_calls_limit=limits.llm_calls_limit,
            fixer_iterations_limit=limits.fixer_iterations_limit,
            test_summary=test_summary(board),
        )
    reason = "Orchestrator finished without passing tests and approved patch review."
    budget_exceeded = None
    if board.stop_reason == "llm_reserve":
        reason = "Only the LLM calls reserved for a patch review were left; no fixer round could start."
        budget_exceeded = "llm_calls"
    elif review and review.batch_decision == "revise":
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
        input_tokens=board.input_tokens,
        output_tokens=board.output_tokens,
        budget_exceeded=budget_exceeded,
        llm_calls_limit=limits.llm_calls_limit,
        fixer_iterations_limit=limits.fixer_iterations_limit,
        test_summary=test_summary(board),
    )


def build_orchestrator_agent(
    board: Blackboard,
    tracker: BudgetTracker,
    callbacks: list[BaseCallbackHandler] | None = None,
):
    """Create a per-run deep agent with subagents and orchestrator tools."""
    _register_migration_harness()
    model = make_chat_model(temperature=AGENT_TEMPERATURE, num_predict=orchestrator_num_predict())
    subagents = [
        build_web_search_subagent(board.spec.migration_type),
        build_fixer_compiled_subagent(tracker),
        build_patch_reviewer_subagent(board.spec.target_repo_path),
    ]
    tools = build_orchestrator_tools(board, tracker, callbacks=callbacks)
    return create_deep_agent(
        model=model,
        tools=tools,
        system_prompt=orchestrator_system_prompt,
        subagents=subagents,
        # The Deep Agents tools (filesystem, execute, task, write_todos) are never offered, nor
        # described: their presence broke Gemini's tool calls.
        middleware=[
            TransientModelRetry(on_exhausted="raise"),
            OfferedTools({tool.name for tool in tools}),
            OwnSystemPrompt(orchestrator_system_prompt),
        ],
        name="migration_orchestrator",
    )


def run_deep_orchestrator_node(
    state: dict[str, Any], config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    """Invoke the deep orchestrator; merge task results; return outcome + blackboard.

    Handlers under ``configurable.study_callbacks`` (an evaluation's tracer) join the
    pipeline's own: the orchestrator passes its callback list explicitly to every
    subagent, so handlers attached to the outer graph alone would not see them.
    The annotation is spelled ``Optional[...]`` on purpose: with postponed annotations
    LangGraph does not recognise ``RunnableConfig | None`` and would pass no config.
    """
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

    callbacks = build_pipeline_callbacks(budget_tracker=tracker, board=board)
    callbacks += list(((config or {}).get("configurable") or {}).get("study_callbacks") or [])
    agent = build_orchestrator_agent(board, tracker, callbacks=callbacks)
    user_message = build_orchestrator_initial_message(board, limits)
    log_pipeline_section("deep_orchestrator", phase="start")
    log_write("  [deep_orchestrator] Starting migration orchestrator agent...")
    started_config: dict[str, Any] = {
        "recursion_limit": orchestrator_recursion_limit(),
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
            result = _invoke_orchestrator_with_tool_call_repair(agent, messages, started_config)
            messages = list(result.get("messages", []))
            sync_blackboard_from_messages(board, messages)
            if derive_migration_outcome(board).status == "success" or resumes >= max_resumes():
                break
            reason = pending_work(board)
            if reason is None or tracker.check_llm_budget():
                break
            resumes += 1
            log_write(f"  [deep_orchestrator] RESUME {resumes}/{max_resumes()}: {reason}")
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
    except NoProgress as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        outcome = derive_migration_outcome(board, abort_reason=str(exc)).model_copy(update={"stop_reason": "no_progress"})
        log_write(format_budget_log_block(board, limits))
        return {
            "blackboard": board.model_dump(mode="json"),
            "outcome": outcome.model_dump(mode="json"),
        }
    except GraphRecursionError as exc:
        log_agent_invoke_error("migration_orchestrator", started_at, exc)
        run_budget_exhaustion_fallback(board, tracker)
        outcome = derive_migration_outcome(board)
        if outcome.status != "success":
            outcome = derive_migration_outcome(board, abort_reason=f"Orchestrator recursion limit reached: {exc}")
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
