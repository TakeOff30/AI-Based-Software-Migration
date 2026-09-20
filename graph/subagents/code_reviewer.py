"""Code reviewer Deep Agents subagent (OccurrenceManifest via response_format)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from graph.blackboard_utils import merge_manifest
from graph.subagent_results import parse_subagent_structured_output
from models import Blackboard, OccurrenceManifest
from system_prompts import code_reviewer_system_prompt
from tools import filesystem

_DEFAULT_NUM_PREDICT = 8192


def code_reviewer_num_predict() -> int | None:
    """Max generated tokens for code-reviewer-agent LLM calls (``CODE_REVIEWER_NUM_PREDICT``).

    A runaway generation on a slow endpoint once produced 31k tokens in one
    web-search turn and stalled the task past its deadline; the cap ends it.
    """
    raw = os.getenv("CODE_REVIEWER_NUM_PREDICT", str(_DEFAULT_NUM_PREDICT)).strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    return int(raw)

CODE_REVIEWER_AGENT_NAME = "code-reviewer-agent"


def _resolve_repo_path(repo_path: Path) -> str:
    """Absolute path for tool calls inside the pipeline container."""
    if repo_path.is_absolute():
        return str(repo_path)
    root = Path(os.getenv("PIPELINE_PROJECT_ROOT", "/app"))
    return str((root / repo_path).resolve())


def code_reviewer_tools() -> list[StructuredTool]:
    return [
        StructuredTool.from_function(filesystem.list_files),
        StructuredTool.from_function(filesystem.get_imports),
        StructuredTool.from_function(filesystem.grep_pattern),
        StructuredTool.from_function(filesystem.parse_ast_calls),
        StructuredTool.from_function(filesystem.read_file),
    ]


def build_code_reviewer_subagent() -> dict[str, Any]:
    """SubAgent spec for ``create_deep_agent(..., subagents=[...])``."""
    return {
        "name": CODE_REVIEWER_AGENT_NAME,
        "description": (
            "Searches the target repo for call sites affected by SBOM package upgrades. "
            "Returns OccurrenceManifest with coverage and uncovered_packages for discovery loops."
        ),
        "system_prompt": code_reviewer_system_prompt,
        "tools": code_reviewer_tools(),
        "response_format": OccurrenceManifest,
    }


def build_code_reviewer_task(
    board: Blackboard,
    *,
    orchestrator_hints: str | None = None,
    orchestrator_instructions: str | None = None,
) -> str:
    """Task brief passed to ``task(name='code-reviewer-agent', task=...)``."""
    instructions = orchestrator_instructions if orchestrator_instructions is not None else orchestrator_hints
    spec = board.spec.model_dump(mode="json")
    baseline_payload: Any = None
    if board.baseline is not None:
        baseline_payload = board.baseline.model_dump(mode="json")
    prior_manifest: Any = None
    if board.manifest is not None:
        prior_manifest = {
            "coverage": board.manifest.coverage,
            "uncovered_packages": board.manifest.uncovered_packages,
            "packages_found": board.manifest.packages_found,
            "files_affected": board.manifest.files_affected,
        }
    payload = {
        "migration_spec": spec,
        "resolved_paths": {
            "target_repo": _resolve_repo_path(board.spec.target_repo_path),
            "source_repo": _resolve_repo_path(board.spec.source_repo_path),
        },
        "baseline_test_run": baseline_payload,
        "prior_manifest": prior_manifest,
        "orchestrator_scoping_hints": instructions,
        "orchestrator_instructions": instructions,
        "changed_packages": sorted(board.spec.sbom_diff.all_changed_packages),
    }
    return json.dumps(payload, indent=2, default=str)


def apply_code_reviewer_result(board: Blackboard, task_tool_content: str) -> OccurrenceManifest:
    """Parse subagent JSON from a ``task`` ToolMessage and merge onto the blackboard."""
    manifest = parse_subagent_structured_output(task_tool_content, OccurrenceManifest)
    merge_manifest(board, manifest)
    return manifest
