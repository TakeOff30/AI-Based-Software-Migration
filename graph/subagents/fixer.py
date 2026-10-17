"""Fixer Deep Agents CompiledSubAgent (propose → format ``ProposedPatchBatch``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from deepagents.middleware.subagents import CompiledSubAgent

from graph.blackboard_utils import merge_proposed
from graph.subagent_results import parse_subagent_structured_output
from graph.subgraphs.fixer_graph import compile_fixer_graph
from graph.utils import summarize_test_snapshot
from models import Blackboard, ProposedPatchBatch
from utils.budget_tracker import BudgetTracker
from utils.unified_diff import new_line_ranges

FIXER_AGENT_NAME = "fixer-agent"
#: Lines shown above and below each hunk the last round applied, and the cap on all windows together.
EDITED_WINDOW_CONTEXT = 10
EDITED_WINDOWS_MAX_CHARS = 12_000


def _summarize_prior_proposed(batch: ProposedPatchBatch | None) -> dict[str, Any] | None:
    """Compact prior wave summary for fixer prompts (avoid re-sending full diffs)."""
    if batch is None:
        return None
    return {
        "wave_id": batch.wave_id,
        "fixer_summary": batch.fixer_summary,
        "patch_count": len(batch.patches),
        "patch_file_paths": [patch.file_path for patch in batch.patches],
        "api_mappings": batch.api_mappings,
        "undefined_names": batch.undefined_names,
    }


def _unapplied_patches(board: Blackboard) -> list[dict[str, str]]:
    """Patches of the current batch not applied: the reviewer sent them back."""
    batch = board.proposed
    if batch is None:
        return []
    applied: set[Path] = set()
    if board.last_apply is not None and board.last_apply.iteration == batch.wave_id:
        applied = {Path(r.file_path).resolve() for r in board.last_apply.results if r.status == "applied" and r.file_path}
    return [
        {"file_path": patch.file_path, "unified_diff": patch.unified_diff}
        for patch in batch.patches
        if Path(patch.file_path).resolve() not in applied
    ]


def edited_windows(board: Blackboard) -> list[dict[str, Any]]:
    """The lines around each hunk the last round applied, as the files are now.

    Every round starts a new agent; without these the next round read the same files again (dspy:
    `test_lm.py` 36 times, `lm.py` 27 times in five rounds).
    """
    batch, report = board.proposed, board.last_apply
    if batch is None or report is None or report.iteration != batch.wave_id:
        return []
    applied = {Path(r.file_path).resolve() for r in report.results if r.status == "applied" and r.file_path}
    root = Path(board.spec.target_repo_path).resolve()
    windows: list[dict[str, Any]] = []
    budget = EDITED_WINDOWS_MAX_CHARS
    for patch in batch.patches:
        path = Path(patch.file_path).resolve()
        if path not in applied or not path.is_file() or not path.is_relative_to(root):
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for first, last in _merged_windows(new_line_ranges(patch.unified_diff), len(lines)):
            content = "\n".join(f"{n}: {lines[n - 1]}" for n in range(first, last + 1))
            if len(content) > budget:
                return windows
            budget -= len(content)
            windows.append({
                "file_path": path.relative_to(root).as_posix(),
                "start_line": first,
                "end_line": last,
                "content": content,
            })
    return windows


def _merged_windows(ranges: list[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ranges):
        first, last = max(first - EDITED_WINDOW_CONTEXT, 1), min(last + EDITED_WINDOW_CONTEXT, total)
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        elif first <= last:
            merged.append((first, last))
    return merged


def build_fixer_compiled_subagent(
    budget_tracker: BudgetTracker | None = None,
) -> CompiledSubAgent:
    """CompiledSubAgent spec for ``create_deep_agent(..., subagents=[...])``."""
    return {
        "name": FIXER_AGENT_NAME,
        "description": (
            "Produces ProposedPatchBatch from OccurrenceManifest and knowledge notes. "
            "Does not apply patches or run tests — orchestrator reviews then applies."
        ),
        "runnable": compile_fixer_graph(budget_tracker),
    }


def _target_library(board: Blackboard) -> dict[str, Any] | None:
    if not board.target_libraries and not board.target_inspection_note:
        return None
    return {
        "import_roots": {library.distribution: library.import_roots for library in board.target_libraries},
        "surface": "\n\n".join(library.listing for library in board.target_libraries),
        "installed_files": (
            "list_installed_package, read_installed_package_file and grep_installed_packages read them"
            if board.target_packages_dir
            else None
        ),
        "note": board.target_inspection_note,
    }


def _directives(board: Blackboard) -> str | None:
    """The board's directives, plus the target-library members the code uses that do not exist."""
    missing = board.nonexistent_target_members
    if not missing:
        return board.fixer_directives
    section = "\n".join(
        ["These target-library members do not exist in the installed version; use members from target_library:"]
        + missing
    )
    return f"{board.fixer_directives}\n\n{section}" if board.fixer_directives else section


def build_fixer_task(
    board: Blackboard,
    *,
    orchestrator_instructions: str | None = None,
    round_call_cap: int | None = None,
) -> str:
    """Task brief passed to ``task(name='fixer-agent', task=...)``.

    The fixer graph forwards only known payload keys to the model, so the target library travels
    inside `migration_spec` (as `target_library`) and its missing members inside `fixer_directives`.
    """
    spec = board.spec.model_dump(mode="json")
    if (target_library := _target_library(board)) is not None:
        spec["target_library"] = target_library
    manifest_payload: Any = None
    if board.manifest is not None:
        manifest_payload = board.manifest.model_dump(mode="json")
    prior_payload: Any = _summarize_prior_proposed(board.proposed)
    # The baseline is the failure signal until a patch was tested; then last_test supersedes it.
    baseline_payload = summarize_test_snapshot(board.baseline) if board.last_test is None else None
    knowledge_payload = [n.model_dump(mode="json") for n in board.knowledge]
    payload = {
        "migration_spec": spec,
        "occurrence_manifest": manifest_payload,
        "knowledge": knowledge_payload,
        "prior_proposed": prior_payload,
        "carry_over": _unapplied_patches(board),
        "edited_windows": edited_windows(board),
        "fixer_directives": _directives(board),
        "last_test": summarize_test_snapshot(board.last_test),
        "baseline": baseline_payload,
        "wave_id": board.wave + 1,
        "orchestrator_instructions": orchestrator_instructions,
        "round_call_cap": round_call_cap,
    }
    return json.dumps(payload, indent=2, default=str)


def apply_fixer_result(board: Blackboard, task_tool_content: str) -> ProposedPatchBatch:
    """Parse subagent JSON from a ``task`` ToolMessage and merge onto the blackboard."""
    batch = parse_subagent_structured_output(task_tool_content, ProposedPatchBatch)
    merge_proposed(board, batch)
    return batch
