"""Patch reviewer Deep Agents subagent (PatchReview before deterministic apply)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from graph.blackboard_utils import merge_patch_review
from graph.manifest_prompt import ManifestPromptRenderer
from graph.subagent_results import parse_subagent_structured_output
from models import Blackboard, PatchReview
from models.patching import PatchReviewItem
from system_prompts import patch_reviewer_system_prompt
from utils.source_paths import is_test_path
from tools.repo_scope import RepoScopedFileTools
from utils.agent_utils import DEFAULT_SUBAGENT_NUM_PREDICT

logger = logging.getLogger(__name__)

PATCH_REVIEWER_AGENT_NAME = "patch-reviewer-agent"
_DEFAULT_FAST_PATH_MAX_PATCHES = 6
_DEFAULT_FAST_PATH_MAX_DIFF_LINES = 20

def patch_reviewer_num_predict() -> int | None:
    """Max generated tokens for patch-reviewer LLM calls (``PATCH_REVIEWER_NUM_PREDICT``)."""
    raw = os.getenv("PATCH_REVIEWER_NUM_PREDICT", str(DEFAULT_SUBAGENT_NUM_PREDICT)).strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    return int(raw)


def patch_reviewer_tools(repo_root: Path | str) -> list[StructuredTool]:
    return RepoScopedFileTools(repo_root).tools("read_file", "grep_pattern")


def build_patch_reviewer_subagent(repo_root: Path | str) -> dict[str, Any]:
    return {
        "name": PATCH_REVIEWER_AGENT_NAME,
        "description": (
            "Reviews proposed patches against the occurrence manifest for scope and "
            "precision. Returns PatchReview with approve/revise/abort batch_decision."
        ),
        "system_prompt": patch_reviewer_system_prompt,
        "tools": patch_reviewer_tools(repo_root),
        "response_format": PatchReview,
    }


def build_patch_reviewer_task(
    board: Blackboard,
    *,
    orchestrator_instructions: str | None = None,
) -> str:
    if board.proposed is None:
        raise ValueError("patch_reviewer requires proposed patches on the blackboard")
    payload = {
        "migration_spec": board.spec.model_dump(mode="json"),
        "knowledge": [n.model_dump(mode="json") for n in board.knowledge],
        "proposed": board.proposed.model_dump(mode="json"),
        "orchestrator_instructions": orchestrator_instructions,
    }
    # The fixer's one-line-per-member view: raw rows grew the first prompt to 157k tokens.
    manifest_text = ManifestPromptRenderer(Path(board.spec.target_repo_path)).render(
        board.manifest, error_text=None
    )
    return f"{json.dumps(payload, indent=2, default=str)}\n{manifest_text}"


def _normalize_path_key(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _count_changed_diff_lines(diff: str) -> int:
    """Count added/removed hunk lines, excluding file headers and hunk headers."""
    count = 0
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("@@"):
            continue
        if line.startswith("+") or line.startswith("-"):
            count += 1
    return count


def _path_suffix_match(candidate: str, reference: str) -> bool:
    candidate_key = _normalize_path_key(candidate)
    reference_key = _normalize_path_key(reference)
    if candidate_key == reference_key:
        return True
    return candidate_key.endswith(f"/{reference_key}") or reference_key.endswith(
        f"/{candidate_key}"
    )


def _patch_in_manifest_scope(patch_file_path: str, board: Blackboard) -> bool:
    """A production patch on a manifest file, or a test patch on a test-harness site.

    Test patches never take the fast path when test edits are forbidden: the
    test-edit gate refuses them at apply, and the reviewer should say so first.
    """
    manifest = board.manifest
    if manifest is None:
        return False
    if is_test_path(_normalize_path_key(patch_file_path), board.spec.ecosystem):
        if board.spec.test_edit_policy == "forbid":
            return False
        rows = manifest.test_occurrences
    else:
        rows = manifest.occurrences
    return any(_path_suffix_match(patch_file_path, occ.file_path) for occ in rows)


def build_trivial_patch_review(board: Blackboard) -> PatchReview | None:
    """
    Auto-approve small manifest-scoped patch batches without an LLM call.

    Skips the reviewer when the proposed batch is tiny (default: at most six
    patches, each with at most twenty changed diff lines).
    """
    if board.proposed is None or not board.proposed.patches:
        return None

    max_patches = int(
        os.getenv("PATCH_REVIEWER_FAST_PATH_MAX_PATCHES", str(_DEFAULT_FAST_PATH_MAX_PATCHES))
    )
    max_changed_lines = int(
        os.getenv(
            "PATCH_REVIEWER_FAST_PATH_MAX_DIFF_LINES",
            str(_DEFAULT_FAST_PATH_MAX_DIFF_LINES),
        )
    )
    patches = board.proposed.patches
    if len(patches) > max_patches:
        return None

    items: list[PatchReviewItem] = []
    for patch in patches:
        diff = patch.unified_diff.strip()
        if not diff:
            return None
        if _count_changed_diff_lines(diff) > max_changed_lines:
            return None
        if not _patch_in_manifest_scope(patch.file_path, board):
            return None
        items.append(
            PatchReviewItem(
                file_path=patch.file_path,
                decision="approve",
                scope_ok=True,
                minimal_ok=True,
            )
        )

    logger.info(
        "patch-reviewer fast_path: auto-approved %d patch(es) for wave %s",
        len(items),
        board.proposed.wave_id,
    )
    return PatchReview(
        items=items,
        batch_decision="approve",
        reviewer_summary="Auto-approved trivial patch batch (fast path).",
    )


def apply_patch_reviewer_result(board: Blackboard, task_tool_content: str) -> PatchReview:
    review = parse_subagent_structured_output(task_tool_content, PatchReview)
    merge_patch_review(board, review)
    return review
