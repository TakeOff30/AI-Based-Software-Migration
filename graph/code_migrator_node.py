import json
import logging
import os
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool

from utils.agent_utils import (
    invoke_with_provider_retry,
    migration_plan_iteration,
    serialize_tool_message,
)
from utils.chat_models import make_chat_model
from utils.live_callback import LiveAgentCallback
from utils.research_budget import ResearchBudget, research_budget_from_env

from models.pipeline_state import PipelineState
from system_prompts import (
    BASELINE_IN_PROMPT_ENV,  # noqa: F401  (re-exported for callers and tests)
    baseline_in_prompt_enabled,
    code_migrator_system_prompt,
    resolve_prompt_set,
)
from tools import diff_tools, filesystem, knowledge, reporting
from utils import (
    log_agent_actions,
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
    log_structured_output,
)

from .manifest_prompt import ManifestPromptRenderer
from .migration_plan_builder import MigrationPlanBuilder


logger = logging.getLogger(__name__)


#: Held fixed for a study; recorded in `study.json` by the case-study runner.
MIGRATOR_TEMPERATURE = 0.1


def _migrator_recursion_limit() -> int:
    return max(12, int(os.getenv("CODE_MIGRATOR_RECURSION_LIMIT", "48")))


def _collect_findings(messages: list[BaseMessage]) -> dict[str, Any]:
    essential_tool_outputs: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            serialized = serialize_tool_message(message)
            name = serialized.get("name")
            content = serialized.get("content", {})
            if not isinstance(content, dict):
                continue

            # Only compute_diff outputs feed the MigrationPlan builder.
            if name == "compute_diff":
                unified_diff = content.get("unified_diff")
                essential_tool_outputs.append(
                    {
                        "name": name,
                        "content": {
                            "status": content.get("status"),
                            "file_path": content.get("file_path"),
                            "has_changes": content.get("has_changes"),
                            "unified_diff": unified_diff,
                            "diff": unified_diff or content.get("diff"),
                            "lines_added": content.get("lines_added"),
                            "lines_removed": content.get("lines_removed"),
                            "error": content.get("error"),
                        },
                    }
                )
    final_summary = (
        f"Collected {len(essential_tool_outputs)} compute_diff tool outputs from CodeMigrator."
    )
    return {
        "essential_tool_outputs": essential_tool_outputs,
        "final_summary": final_summary,
    }


# The baseline output is pytest's full run; collection errors sit at the top and
# the summary at the bottom, so keep both ends when it is too long for a prompt.
_BASELINE_HEAD_CHARS = 3000
_BASELINE_TAIL_CHARS = 5000


def _baseline_excerpt(
    raw_output: str,
    *,
    head_chars: int = _BASELINE_HEAD_CHARS,
    tail_chars: int = _BASELINE_TAIL_CHARS,
) -> str:
    if len(raw_output) <= head_chars + tail_chars:
        return raw_output
    omitted = len(raw_output) - head_chars - tail_chars
    return (
        raw_output[:head_chars]
        + f"\n... [{omitted} chars truncated] ...\n"
        + raw_output[-tail_chars:]
    )


def _baseline_text(state: PipelineState) -> str:
    """The harness's test output before any migration, unless the ablation switch hides it."""
    if not baseline_in_prompt_enabled():
        return ""
    return ((state.baseline_test_report or {}).get("raw_output") or "").strip()


def _baseline_section(state: PipelineState) -> str:
    """First run only: the failures the migration has to fix, straight from the harness."""
    if state.validation_report is not None:
        return ""
    raw = _baseline_text(state)
    if not raw:
        return ""
    verdict = "passed" if (state.baseline_test_report or {}).get("passed") else "FAILED"
    return (
        f"Baseline test run before any migration ({verdict}). These failures are what "
        "the migration must fix; the traceback paths name the files to patch:\n"
        f"{_baseline_excerpt(raw)}\n\n"
    )


def _manifest_section(state: PipelineState) -> str:
    """The legacy prompt set keeps the JSON dump it was written against."""
    if resolve_prompt_set() == "legacy":
        return f"OccurrenceManifest:\n{_to_prompt_json(state.occurrence_manifest)}"
    renderer = ManifestPromptRenderer(Path(state.migration_spec.target_repo_path))
    return renderer.render(state.occurrence_manifest, error_text=_baseline_text(state) or None)


def _manifest_instruction() -> str:
    if resolve_prompt_set() == "legacy":
        return ""
    return (
        "Rows with status `removed` use a member that no longer exists in the upgraded "
        "version: patch every one of them. Rows marked * use a member the failing test "
        "output names: start with those files. `kept` rows still resolve but may have "
        "changed signature or behaviour; check them against the API change. "
    )


def _build_user_message(state: PipelineState) -> str:
    spec_json = _to_prompt_json(state.migration_spec)
    migration_plan_json = _to_prompt_json(state.migration_plan)
    validation_json = _to_prompt_json(state.validation_report)

    return (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        f"{_manifest_section(state)}\n\n"
        f"{_baseline_section(state)}"
        "Previous MigrationPlan (null on first run):\n"
        f"{migration_plan_json}\n\n"
        "Previous ValidationReport (null on first run):\n"
        f"{validation_json}\n\n"
        "Follow the CodeMigrator procedure end-to-end. The downstream formatter "
        "relies primarily on compute_diff tool outputs—you must invoke "
        "compute_diff once per distinct patch/file change required by the "
        "OccurrenceManifest (cover every occurrence that needs a code edit; do "
        f"not skip patches). {_manifest_instruction()}"
        "Prefer complete coverage over summarizing missing "
        "diffs, and avoid unnecessary narration. "
        "Use fetch_changelog/web_search only when needed (for uncertainty or "
        "missing migration details). Prefer local code context and model "
        "knowledge when sufficient. If you do lookups, restrict them to "
        "OccurrenceManifest package_name fields directly related to unresolved "
        "occurrence APIs; avoid unrelated sbom/project-wide dependency sweeps. "
        "The downstream formatter node will produce the final "
        "MigrationPlan."
    )


def _to_prompt_json(value: Any) -> str:
    if value is None:
        return "null"
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str)


def _build_tools(budget: ResearchBudget) -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(budget.wrap(knowledge.fetch_changelog)),
        StructuredTool.from_function(budget.wrap(knowledge.web_search)),
        StructuredTool.from_function(diff_tools.compute_diff),
        StructuredTool.from_function(reporting.append_report_section),
    ]


# One agent for the process, built at import before AgentOps instruments LangGraph
# (building agents after that point fails); the budget is reset per pass instead.
_RESEARCH_BUDGET = ResearchBudget(max_calls=research_budget_from_env())

_CODE_MIGRATOR_AGENT = create_agent(
    model=make_chat_model(temperature=MIGRATOR_TEMPERATURE),
    tools=_build_tools(_RESEARCH_BUDGET),
    system_prompt=code_migrator_system_prompt,
    name="code_migrator_agent",
)


_PLAN_BUILDER = MigrationPlanBuilder()


def migrate_code_node(state: PipelineState) -> dict[str, Any]:
    """Worker node: runs the migration ReAct loop and stores findings in state."""
    user_message = _build_user_message(state)

    _RESEARCH_BUDGET.reset(max_calls=research_budget_from_env())
    started_at = log_agent_invoke_start(
        "code_migrator_agent",
        {"user_message_chars": len(user_message), "research_budget": _RESEARCH_BUDGET.max_calls},
    )
    try:
        result = invoke_with_provider_retry(
            lambda: _CODE_MIGRATOR_AGENT.invoke(
                {"messages": [{"role": "user", "content": user_message}]},
                {
                    "recursion_limit": _migrator_recursion_limit(),
                    "callbacks": [LiveAgentCallback("code_migrator_agent")],
                },
            )
        )
        log_agent_invoke_end("code_migrator_agent", started_at, result)
    except Exception as exc:
        log_agent_invoke_error("code_migrator_agent", started_at, exc)
        raise

    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("code_migrator_agent", messages)

    findings = _collect_findings(messages)
    vr = state.validation_report
    if (
        vr is not None
        and vr.next_action == "retry"
        and vr.failures
        and not findings.get("essential_tool_outputs")
        and not any(f.error_type == "InfrastructureError" for f in vr.failures)
    ):
        logger.warning(
            "code_migrator_agent returned no compute_diff outputs while ValidationReport requested retry "
            "(non-infrastructure failures present)."
        )
    return {"migrator_findings": findings}


def migration_plan_formatter_node(state: PipelineState) -> dict[str, Any]:
    """Formatter node: builds the `MigrationPlan` from compute_diff outputs, no model."""
    findings = state.migrator_findings or {}
    plan = _PLAN_BUILDER.build(
        tool_outputs=findings.get("essential_tool_outputs", []),
        manifest=state.occurrence_manifest,
        previous_plan=state.migration_plan,
        iteration=migration_plan_iteration(state.validation_report),
    )
    log_structured_output("migration_plan_formatter", plan)
    return {"migration_plan": plan}
