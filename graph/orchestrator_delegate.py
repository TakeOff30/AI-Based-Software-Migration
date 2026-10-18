"""Invoke migration subagents from orchestrator tools (avoids fragile ``task`` JSON)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, TypeVar

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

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
    WebSearchToolContext,
)
from graph.pipeline_errors import SubagentOutputError, SubagentPreconditionError
from graph.subagent_results import format_subagent_task_message, parse_subagent_structured_output
from graph.migrator_findings import classify_fixer_zero_patch_reason
from graph.subgraphs.fixer_graph import compile_fixer_graph
from models import Blackboard, OccurrenceManifest, PatchReview, ProposedPatchBatch, ResearchDigest
from models.research import research_digest_for
from utils.code_retrieval import import_name_for
from utils.source_paths import is_test_path
from tools.installed_packages import installed_package_tools
from system_prompts import (
    patch_reviewer_system_prompt,
    web_search_system_prompt,
)
from utils.agent_middleware import RepeatedCallGuard, TransientModelRetry
from utils.agent_utils import (
    AGENT_TEMPERATURE,
    AgentRun,
    close_dangling_tool_calls,
    invoke_with_provider_retry,
    make_chat_model,
    sanitize_llm_error_for_repair,
    stream_agent_to_completion,
)
from utils.budget_tracker import BudgetTracker

WEB_SEARCH_REPEAT_HINT = (
    " Doing it again will not help: search for something new, or answer with ResearchDigest"
    " from what you found."
)


T = TypeVar("T", bound=BaseModel)


def _recursion_limit(env_key: str, default: int) -> int:
    return max(12, int(os.getenv(env_key, str(default))))


def web_search_recursion_limit() -> int:
    return _recursion_limit("WEB_SEARCH_RECURSION_LIMIT", 16)


def patch_reviewer_recursion_limit() -> int:
    return _recursion_limit("PATCH_REVIEWER_RECURSION_LIMIT", 16)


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


def _answer_tool(schema: type[BaseModel], check: Callable[[Any], list[str]] | None = None) -> StructuredTool:
    """The agent's final answer as an ordinary tool named after *schema*.

    Not LangChain's ToolStrategy: that forces a tool call on every turn (tool_choice="any"),
    which gpt-oss's OpenRouter providers answer with an empty error. Provider-native output
    came back as Markdown. An unforced call carries its arguments as JSON. The run does not end
    on the call (return_direct would end it on a validation error too, before the model could
    correct its answer); the validated answer is the tool result's artifact.

    `check` names what makes a valid answer unacceptable (a test file approved without a
    rationale); such an answer is not recorded and the model is asked to send it again.
    """

    def submit(**answer: Any) -> tuple[str, BaseModel | None]:
        validated, feedback = schema.model_validate(answer), ""
        if check is not None and (problems := check(validated)):
            return (
                f"{schema.__name__} not recorded: approving a test file needs a rationale (what the edit changes "
                f"and why it migrates harness code instead of standing in for the library). Missing for: "
                f"{', '.join(problems)}. Call {schema.__name__} again with a rationale for each, or revise them.",
                None,
            )
        if isinstance(validated, ResearchDigest):
            validated, feedback = validated.accept()
        if feedback:
            return (
                f"{schema.__name__} recorded, but {feedback} To keep those notes, rewrite them that way and "
                f"call {schema.__name__} again with every note; otherwise reply with the word done.",
                validated,
            )
        return (
            f"{schema.__name__} recorded. Your work is done: reply with the word done.",
            validated,
        )

    return StructuredTool.from_function(
        func=submit,
        name=schema.__name__,
        description=f"Submit your final {schema.__name__}. Call it once, when your work is done.",
        args_schema=schema,
        response_format="content_and_artifact",
    )


_ANSWER_TOOL_NAMES = (ResearchDigest.__name__, PatchReview.__name__)


def _structured_from_agent_result(result: dict[str, Any]) -> Any:
    """Return structured agent output: the last accepted answer-tool call, else the last AI text."""
    structured = result.get("structured_response")
    if structured is not None:
        return structured
    messages = result.get("messages") or []
    for message in reversed(messages):
        if (
            isinstance(message, ToolMessage)
            and message.name in _ANSWER_TOOL_NAMES
            and message.status != "error"
            and isinstance(message.artifact, BaseModel)
        ):
            return message.artifact
    for message in reversed(messages):
        if isinstance(message, (ToolMessage, HumanMessage)):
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
            f"Call the `{schema.__name__}` tool with your answer as its arguments. "
            "No markdown or prose."
        )
    )


#: `__start__` plus one structured-output step, with room for one disobedient tool
#: round and two validation retries.
_STRUCTURED_REPAIR_RECURSION_LIMIT = 6


def _budget_spent_message(schema: type[BaseModel], partial_hint: str | None) -> HumanMessage:
    hint = f" {partial_hint}" if partial_hint else ""
    return HumanMessage(
        content=(
            f"Your tool budget is spent. Call the `{schema.__name__}` tool now with what you have "
            f"found so far; do not call any research or file tool. Empty lists are "
            f"acceptable.{hint}"
        )
    )


def _parse_run_answer(run: AgentRun, schema: type[T]) -> tuple[T | None, str | None]:
    """The run's answer: its structured response, or else the reply LangChain's strict
    native-output parse rejected, read leniently (JSON inside prose or a code fence)."""
    parsed, error = _parse_structured_candidate(_structured_from_agent_result(run.state), schema)
    failed = run.structured_output_error
    if parsed is None and failed is not None and failed.ai_message.text:
        recovered, _ = _parse_structured_candidate(failed.ai_message.text, schema)
        if recovered is not None:
            return recovered, None
    return parsed, error


def _invoke_agent_with_structured_repair(
    agent: Any,
    *,
    initial_messages: list[HumanMessage],
    config: dict[str, Any],
    schema: type[T],
    agent_name: str,
    partial_hint: str | None = None,
) -> T:
    """Run an agent once; on no parsable answer, one repair turn.

    After a recursion-limit stop the repair asks for the partial result under a small
    recursion limit, so the work done so far is kept instead of failing the handoff.
    """
    run = invoke_with_provider_retry(
        lambda: stream_agent_to_completion(
            agent,
            {"messages": initial_messages},
            config,
            agent_name=agent_name,
            keep_tool_call_errors=True,
        )
    )
    parsed, error = _parse_run_answer(run, schema)
    if parsed is not None:
        return parsed

    prior_messages = close_dangling_tool_calls(list(run.state.get("messages") or initial_messages))
    failed_reply = run.structured_output_error
    if failed_reply is not None:
        # The unparseable reply is not in the snapshot; show it to the model with the error.
        if not failed_reply.ai_message.tool_calls:
            prior_messages.append(failed_reply.ai_message)
        error = str(getattr(failed_reply, "source", failed_reply))
    if run.tool_call_error is not None:
        error = (
            "your last reply's tool call could not be parsed by the provider: "
            f"{sanitize_llm_error_for_repair(run.tool_call_error)}"
        )
    if run.recursion_limit_hit:
        repair = _budget_spent_message(schema, partial_hint)
        repair_config = {**config, "recursion_limit": _STRUCTURED_REPAIR_RECURSION_LIMIT}
    else:
        repair = _repair_message(schema, error or "unknown parse error")
        repair_config = config
    repair_run = invoke_with_provider_retry(
        lambda: stream_agent_to_completion(
            agent, {"messages": prior_messages + [repair]}, repair_config, agent_name=agent_name
        )
    )
    parsed2, error2 = _parse_run_answer(repair_run, schema)
    if parsed2 is not None:
        return parsed2

    if repair_run.recursion_limit_hit:
        last_error = "recursion limit hit again"
    else:
        last_error = str(repair_run.structured_output_error or error2 or error)
    raise SubagentOutputError(
        agent_name,
        f"{agent_name} returned unparseable structured output after repair. "
        f"Last error: {last_error}",
    )


def _task_message(
    json_payload: str,
    orchestrator_instructions: str | None = None,
) -> HumanMessage:
    return HumanMessage(
        content=format_subagent_task_message(json_payload, orchestrator_instructions)
    )


def _digest_schema(board: Blackboard) -> type[ResearchDigest]:
    """For a substitution, notes may only name the target libraries and packages the target adds.

    Modules are the import roots read from the installed distributions when known (`any_llm` for
    any-llm-sdk), else the mapped import name.
    """
    spec = board.spec
    if spec.migration_type != "substitution":
        return ResearchDigest
    diff = spec.sbom_diff
    packages = list(dict.fromkeys([*spec.target_libraries, *diff.promoted, *diff.added]))
    installed = {library.distribution: library.import_roots for library in board.target_libraries}
    modules = [root for package in packages for root in installed.get(package) or [import_name_for(package)]]
    return research_digest_for(packages, modules=modules)


def invoke_web_search(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    target_packages: list[str] | None = None,
    focus_apis: list[str] | None = None,
    orchestrator_instructions: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> dict[str, Any]:
    """Run web-search-agent and merge ResearchDigest onto the blackboard.

    `research_unavailable` when no search was answered and at least one was blocked, timed out
    or unreachable: an outage, not a finding that the web has nothing.
    """
    schema = _digest_schema(board)
    spec = board.spec
    search = WebSearchToolContext(releases=spec.target_library_versions() if spec.migration_type == "substitution" else {})
    agent = create_agent(
        model=make_chat_model(temperature=AGENT_TEMPERATURE, num_predict=web_search_num_predict()),
        tools=[*web_search_tools(search, board.spec.migration_type), _answer_tool(schema)],
        system_prompt=web_search_system_prompt,
        # Raise once retries run out: a repair turn after a failed call made the model write
        # a digest from memory, without one search, and the fixer trusted it.
        middleware=[TransientModelRetry(on_exhausted="raise"), RepeatedCallGuard(hint=WEB_SEARCH_REPEAT_HINT)],
        name=WEB_SEARCH_AGENT_NAME,
    )
    config = _invoke_config(
        tracker,
        recursion_limit=web_search_recursion_limit(),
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
        schema=schema,
        agent_name=WEB_SEARCH_AGENT_NAME,
        partial_hint=(
            "Include every note you have evidence for; an empty notes list with a summary "
            "of what you searched is acceptable."
        ),
    )
    apply_web_search_result(board, digest.model_dump_json())
    answered = search.successful_searches + search.empty_searches
    unavailable = answered == 0 and search.unavailable_searches > 0
    if unavailable:
        board.research_unavailable += 1
    return {
        "status": "research_unavailable" if unavailable else "ok",
        "subagent": WEB_SEARCH_AGENT_NAME,
        "notes": len(digest.notes),
        "successful_searches": search.successful_searches,
        "empty_searches": search.empty_searches,
        "failed_searches": search.unavailable_searches,
        "summary": digest.summary,
    }


def invoke_fixer(
    board: Blackboard,
    tracker: BudgetTracker,
    *,
    orchestrator_instructions: str | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
    round_call_cap: int | None = None,
) -> dict[str, Any]:
    """Run fixer-agent subgraph and merge ProposedPatchBatch onto the blackboard.

    `round_call_cap` bounds the round's model calls; the fixer is told the number and ends with edits.
    """
    graph = compile_fixer_graph(tracker)
    calls_before = board.llm_calls
    config = _invoke_config(
        tracker,
        recursion_limit=_recursion_limit("CODE_MIGRATOR_RECURSION_LIMIT", 40),
        agent_name=FIXER_AGENT_NAME,
        callbacks=callbacks,
    )
    task_json = build_fixer_task(
        board, orchestrator_instructions=orchestrator_instructions, round_call_cap=round_call_cap
    )
    result = graph.invoke(
        {"messages": [_task_message(task_json)]},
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
        "round_capped": bool(result.get("round_cap_hit")),
    }
    if response["round_capped"]:
        response["round_cap_note"] = (
            f"The round used {board.llm_calls - calls_before} of its {round_call_cap} model calls and was "
            "stopped by the cap, possibly in the middle of its edits: files it had still to change are not "
            "in this batch. Review this batch, "
            "then run_fixer again for the rest."
        )
    if not merged.patches:
        findings = result.get("migrator_findings") or {}
        response["reason"] = classify_fixer_zero_patch_reason(findings)
    return response


def _is_test_in_repo(path: str, board: Blackboard) -> bool:
    """A test file of the target repository, judged on its repository-relative path."""
    root = Path(board.spec.target_repo_path).resolve()
    resolved = (root / path).resolve()
    return resolved.is_relative_to(root) and is_test_path(resolved.relative_to(root), board.spec.ecosystem)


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
            temperature=AGENT_TEMPERATURE,
            num_predict=patch_reviewer_num_predict(),
        ),
        tools=[
            *patch_reviewer_tools(board.spec.target_repo_path),
            *installed_package_tools(board.spec.target_repo_path),
            _answer_tool(
                PatchReview,
                check=lambda review: review.unexplained_test_approvals(lambda path: _is_test_in_repo(path, board)),
            ),
        ],
        system_prompt=patch_reviewer_system_prompt,
        middleware=[TransientModelRetry()],
        name=PATCH_REVIEWER_AGENT_NAME,
    )
    config = _invoke_config(
        tracker,
        recursion_limit=patch_reviewer_recursion_limit(),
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
        # An approve applies and tests immediately, so a partial review must never approve.
        partial_hint=(
            "Review only the patches you have read. If any patch was not reviewed, set "
            "batch_decision to revise and name those files."
        ),
    )
    apply_patch_reviewer_result(board, review.model_dump_json())
    return {
        "status": "ok",
        "subagent": PATCH_REVIEWER_AGENT_NAME,
        "batch_decision": review.batch_decision,
    }
