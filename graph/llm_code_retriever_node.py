"""The ReAct code retriever this pipeline used before CodeQL.

Kept as a selectable strategy (``CODE_RETRIEVER=llm``) so both retrievers can be
benchmarked on the same tasks. A model explores the repo with read-only tools and a
second model coerces its findings into an `OccurrenceManifest`.
"""

import json
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import BaseMessage
from langchain_core.tools import StructuredTool

from models import OccurrenceManifest
from models.pipeline_state import PipelineState
from system_prompts import code_retriever_system_prompt, manifest_formatter_system_prompt
from tools import filesystem, reporting
from utils import (
    log_agent_actions,
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
    log_structured_output,
)
from utils.agent_utils import invoke_with_provider_retry
from utils.chat_models import make_chat_model
from utils.live_callback import LiveAgentCallback
from utils.retrieval_findings import collect_retriever_findings

from .structured_output import coerce_structured_output


def _build_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.list_files),
        StructuredTool.from_function(filesystem.read_file),
        StructuredTool.from_function(filesystem.get_imports),
        StructuredTool.from_function(filesystem.grep_pattern),
        StructuredTool.from_function(filesystem.parse_ast_calls),
        StructuredTool.from_function(reporting.append_report_section),
    ]


_RETRIEVER_AGENT = create_agent(
    model=make_chat_model(temperature=0.1),
    tools=_build_tools(),
    system_prompt=code_retriever_system_prompt,
    name="code_retriever_agent",
)

_FORMATTER_MODEL = make_chat_model(temperature=0.1)


def llm_code_retriever_node(state: PipelineState) -> dict[str, Any]:
    """Worker node: runs the ReAct search loop and stores raw findings in state."""
    migration_spec = state.migration_spec.model_dump(mode="json")
    spec_json = json.dumps(migration_spec, indent=2, default=str)
    baseline_payload = (
        json.dumps(state.baseline_test_report, indent=2, default=str)
        if state.baseline_test_report is not None
        else "null"
    )
    user_message = (
        "Migration Specification:\n"
        f"{spec_json}\n\n"
        "Baseline test run output (suite executed once before retrieval; mirrors "
        "validator semantics — same command and cwd):\n"
        f"{baseline_payload}\n\n"
        "Begin retrieval. Use the read-only tools to locate migration-relevant "
        "uses of packages that changed per the SBOM diff. Finish with one clear "
        "final assistant message that summarizes findings (files, snippets, APIs) "
        "for the downstream formatter; list concrete evidence from tools, do not invent."
    )

    started_at = log_agent_invoke_start(
        "code_retriever_agent",
        {
            "user_message_chars": len(user_message),
            "target_repo_path": migration_spec.get("target_repo_path"),
        },
    )
    try:
        result = invoke_with_provider_retry(
            lambda: _RETRIEVER_AGENT.invoke(
                {"messages": [{"role": "user", "content": user_message}]},
                {"callbacks": [LiveAgentCallback("code_retriever_agent")]},
            )
        )
        log_agent_invoke_end("code_retriever_agent", started_at, result)
    except Exception as exc:
        log_agent_invoke_error("code_retriever_agent", started_at, exc)
        raise

    messages: list[BaseMessage] = result.get("messages", [])
    log_agent_actions("code_retriever_agent", messages)

    findings = collect_retriever_findings(messages)
    return {"retriever_findings": findings}


def manifest_formatter_node(state: PipelineState) -> dict[str, Any]:
    """Formatter node: coerces retriever findings into a validated `OccurrenceManifest`."""
    findings = state.retriever_findings or {}
    manifest = coerce_structured_output(
        model=_FORMATTER_MODEL,
        schema=OccurrenceManifest,
        system_prompt=manifest_formatter_system_prompt,
        findings=findings,
        formatter_name="manifest_formatter_agent",
    )
    log_structured_output("manifest_formatter_agent", manifest)
    return {"occurrence_manifest": manifest}
