"""Collect migrator edit tool outputs and build ``ProposedPatchBatch`` deterministically."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from models.code_retriever import OccurrenceManifest
from models.patching import ProposedPatch, ProposedPatchBatch
from tools.diff_tools import unified_diff_text
from utils.agent_utils import (
    extract_last_valid_json,
    message_text,
    serialize_tool_message,
)


def to_prompt_json(value: Any) -> str:
    if value is None:
        return "null"
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str)


_MIGRATOR_EDIT_TOOLS = frozenset({"compute_diff"})


def _serialize_edit_tool_output(name: str, content: dict[str, Any]) -> dict[str, Any]:
    unified_diff = content.get("unified_diff")
    return {
        "name": name,
        "content": {
            "status": content.get("status"),
            "file_path": content.get("file_path"),
            "has_changes": content.get("has_changes"),
            "unified_diff": unified_diff,
            "diff": unified_diff or content.get("diff"),
            "old_string": content.get("old_string"),
            "new_string": content.get("new_string"),
            "lines_added": content.get("lines_added"),
            "lines_removed": content.get("lines_removed"),
            "reason": content.get("reason"),
            "message": content.get("message"),
            "error": content.get("error"),
        },
    }


_MAX_FAILED_EDIT_OUTPUTS = 24


def collect_migrator_findings(messages: list[BaseMessage]) -> dict[str, Any]:
    essential_tool_outputs: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            serialized = serialize_tool_message(message)
            name = serialized.get("name")
            content = serialized.get("content", {})
            if not isinstance(content, dict):
                continue
            if name in _MIGRATOR_EDIT_TOOLS:
                essential_tool_outputs.append(_serialize_edit_tool_output(name, content))
    # Every successful edit builds the batch; only the failed attempts are capped. Keeping
    # just the last 24 outputs dropped the edits of passes with many refused calls.
    failed = [i for i, output in enumerate(essential_tool_outputs) if output.get("content", {}).get("status") != "success"]
    dropped = set(failed[:-_MAX_FAILED_EDIT_OUTPUTS])
    essential_tool_outputs = [output for i, output in enumerate(essential_tool_outputs) if i not in dropped]
    return {
        "essential_tool_outputs": essential_tool_outputs,
        "final_summary": (
            f"Collected {len(essential_tool_outputs)} compute_diff tool outputs."
        ),
    }


def _normalize_path_key(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _path_suffix_match(candidate: str, reference: str) -> bool:
    candidate_key = _normalize_path_key(candidate)
    reference_key = _normalize_path_key(reference)
    if candidate_key == reference_key:
        return True
    return candidate_key.endswith(f"/{reference_key}") or reference_key.endswith(
        f"/{candidate_key}"
    )


def _parse_manifest(
    occurrence_manifest: dict[str, Any] | OccurrenceManifest | None,
) -> OccurrenceManifest | None:
    if occurrence_manifest is None:
        return None
    if isinstance(occurrence_manifest, OccurrenceManifest):
        return occurrence_manifest
    return OccurrenceManifest.model_validate(occurrence_manifest)


def _parse_prior_proposed(
    prior_proposed: dict[str, Any] | ProposedPatchBatch | None,
) -> ProposedPatchBatch | None:
    if prior_proposed is None:
        return None
    if isinstance(prior_proposed, ProposedPatchBatch):
        return prior_proposed
    data = dict(prior_proposed)
    if not isinstance(data.get("patches"), list):
        data["patches"] = []
    data.setdefault("wave_id", 1)
    return ProposedPatchBatch.model_validate(data)


def _coerce_inline_edit(entry: Any) -> tuple[str, str, str] | None:
    if not isinstance(entry, dict):
        return None
    file_path = entry.get("file_path") or entry.get("path")
    old_string = entry.get("old_string") or entry.get("old_text")
    new_string = entry.get("new_string") or entry.get("new_text")
    if not all(isinstance(value, str) and value for value in (file_path, old_string, new_string)):
        return None
    return str(file_path), old_string, new_string


def _extract_inline_edit_entries(payload: Any) -> list[tuple[str, str, str]]:
    if isinstance(payload, list):
        entries = payload
    elif isinstance(payload, dict):
        for key in ("edits", "patches", "changes", "migrations"):
            if isinstance(payload.get(key), list):
                entries = payload[key]
                break
        else:
            coerced = _coerce_inline_edit(payload)
            return [coerced] if coerced else []
    else:
        return []

    edits: list[tuple[str, str, str]] = []
    for entry in entries:
        coerced = _coerce_inline_edit(entry)
        if coerced is not None:
            edits.append(coerced)
    return edits


def parse_inline_migrator_edits(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    """Recover edit proposals from the migrator's final AIMessage when compute_diff was not used."""
    outputs: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        text = message_text(message).strip()
        if not text:
            continue
        payload = extract_last_valid_json(text)
        if payload is None:
            continue
        for file_path, old_string, new_string in _extract_inline_edit_entries(payload):
            key = (file_path, old_string, new_string)
            if key in seen:
                continue
            seen.add(key)
            outputs.append(
                _serialize_edit_tool_output(
                    "compute_diff",
                    {
                        "status": "success",
                        "file_path": file_path,
                        "old_string": old_string,
                        "new_string": new_string,
                        "has_changes": True,
                    },
                )
            )
        if outputs:
            break
    return outputs


def augment_migrator_findings(
    findings: dict[str, Any],
    messages: list[BaseMessage],
) -> dict[str, Any]:
    """Attach compute_diff counts and inline-edit fallback outputs to migrator findings."""
    tool_outputs = list(findings.get("essential_tool_outputs") or [])
    compute_diff_tool_count = len(tool_outputs)
    augmented = dict(findings)
    augmented["compute_diff_tool_count"] = compute_diff_tool_count

    if tool_outputs:
        augmented["inline_edits_recovered"] = 0
        return augmented

    inline_outputs = parse_inline_migrator_edits(messages)
    if inline_outputs:
        augmented["essential_tool_outputs"] = inline_outputs
        augmented["inline_edits_recovered"] = len(inline_outputs)
        augmented["final_summary"] = (
            f"Recovered {len(inline_outputs)} inline edit(s) from final message."
        )
    else:
        augmented["inline_edits_recovered"] = 0
    return augmented


def classify_fixer_zero_patch_reason(findings: dict[str, Any]) -> str:
    """Diagnose why a fixer wave produced no patches (advisory only; orchestrator decides next).

    - ``no_edits_proposed``: the migrator never called ``compute_diff`` (and no inline edits
      were recovered) — it may need firmer instructions or more web-search context.
    - ``inline_edits_unmatched_on_disk``: edits were parsed from prose but did not match the
      file contents — the ``old_string`` snippets are likely stale or imprecise.
    - ``edits_unmatched_on_disk``: ``compute_diff`` ran but the proposed ``old_string`` did not
      match on disk — usually a precision issue in the chosen anchor text.
    """
    inline_recovered = int(findings.get("inline_edits_recovered") or 0)
    compute_diff_tool_count = int(findings.get("compute_diff_tool_count") or 0)

    if compute_diff_tool_count == 0 and inline_recovered == 0:
        return "no_edits_proposed"
    if inline_recovered > 0:
        return "inline_edits_unmatched_on_disk"
    return "edits_unmatched_on_disk"


def _match_occurrence_ids(
    file_path: str,
    manifest: OccurrenceManifest | None,
) -> list[str]:
    if manifest is None:
        return []
    matched: list[str] = []
    for occurrence in manifest.occurrences:
        if not _path_suffix_match(file_path, occurrence.file_path):
            continue
        if occurrence.id:
            matched.append(occurrence.id)
        else:
            matched.append(f"{occurrence.file_path}:{occurrence.line_start}")
    return matched


def _build_rationale(file_path: str, occurrence_ids: list[str], manifest: OccurrenceManifest | None) -> str:
    if manifest is None or not occurrence_ids:
        return f"Migrate breaking API usage in {Path(file_path).name}"
    id_set = set(occurrence_ids)
    parts: list[str] = []
    for occurrence in manifest.occurrences:
        occ_id = occurrence.id or f"{occurrence.file_path}:{occurrence.line_start}"
        if occ_id in id_set:
            parts.append(f"Migrate {occurrence.api_call} in {occurrence.file_path}")
    if parts:
        return "; ".join(dict.fromkeys(parts))
    return f"Migrate breaking API usage in {Path(file_path).name}"


def _collect_partial_edits(
    findings: dict[str, Any],
) -> dict[str, list[tuple[str, str, str]]]:
    """Map path key → ordered deduped list of (file_path, old_string, new_string)."""
    by_path: dict[str, list[tuple[str, str, str]]] = {}
    seen_edits: set[tuple[str, str, str]] = set()

    for output in findings.get("essential_tool_outputs") or []:
        content = output.get("content") or {}
        if content.get("status") != "success":
            continue
        old_string = content.get("old_string")
        new_string = content.get("new_string")
        file_path = str(content.get("file_path") or "")
        # An empty new_string is a deletion.
        if not file_path or not old_string or not isinstance(new_string, str):
            continue

        path_key = _normalize_path_key(file_path)
        edit_key = (path_key, old_string, new_string)
        if edit_key in seen_edits:
            continue
        seen_edits.add(edit_key)
        by_path.setdefault(path_key, []).append((file_path, old_string, new_string))

    return by_path


def _merge_partial_edits_on_disk(
    file_path: str,
    edits: list[tuple[str, str, str]],
) -> tuple[str | None, str | None]:
    """Apply edits in order against disk; return (baseline, merged) or (None, None)."""
    path = Path(file_path)
    if not path.is_file():
        return None, None

    baseline = path.read_text(encoding="utf-8")
    merged = baseline
    for _, old_string, new_string in edits:
        if old_string not in merged:
            if new_string and new_string in merged:
                continue
            return None, None
        if merged.count(old_string) > 1:
            return None, None
        merged = merged.replace(old_string, new_string, 1)

    if merged == baseline:
        return None, None
    return baseline, merged


def _collect_full_file_diffs(findings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map path key → latest full-file compute_diff output (no old/new fields)."""
    by_path: dict[str, dict[str, Any]] = {}
    for output in findings.get("essential_tool_outputs") or []:
        content = output.get("content") or {}
        if content.get("status") != "success" or not content.get("has_changes"):
            continue
        if content.get("old_string") or content.get("new_string"):
            continue
        unified_diff = content.get("unified_diff") or content.get("diff") or ""
        if not str(unified_diff).strip():
            continue
        file_path = str(content.get("file_path") or "")
        if not file_path:
            continue
        by_path[_normalize_path_key(file_path)] = content
    return by_path


def build_proposed_patch_batch(
    findings: dict[str, Any],
    *,
    wave_id: int,
    occurrence_manifest: dict[str, Any] | OccurrenceManifest | None = None,
    prior_proposed: dict[str, Any] | ProposedPatchBatch | None = None,
) -> ProposedPatchBatch:
    """Build ``ProposedPatchBatch`` from ``compute_diff`` tool outputs."""
    manifest = _parse_manifest(occurrence_manifest)
    prior = _parse_prior_proposed(prior_proposed)
    api_mappings = dict(prior.api_mappings) if prior else {}

    patches: list[ProposedPatch] = []
    partial_by_path = _collect_partial_edits(findings)
    full_by_path = _collect_full_file_diffs(findings)

    for path_key, edits in partial_by_path.items():
        file_path = edits[0][0]
        baseline, merged = _merge_partial_edits_on_disk(file_path, edits)
        if baseline is None or merged is None:
            continue
        unified_diff = unified_diff_text(baseline, merged, file_path)
        if not unified_diff.strip():
            continue
        occurrence_ids = _match_occurrence_ids(file_path, manifest)
        patches.append(
            ProposedPatch(
                file_path=file_path,
                unified_diff=unified_diff,
                occurrence_ids=occurrence_ids,
                rationale=_build_rationale(file_path, occurrence_ids, manifest),
            )
        )

    for path_key, content in full_by_path.items():
        if path_key in partial_by_path:
            continue
        file_path = str(content["file_path"])
        unified_diff = str(content["unified_diff"] or content.get("diff") or "")
        occurrence_ids = _match_occurrence_ids(file_path, manifest)
        patches.append(
            ProposedPatch(
                file_path=file_path,
                unified_diff=unified_diff,
                occurrence_ids=occurrence_ids,
                rationale=_build_rationale(file_path, occurrence_ids, manifest),
            )
        )

    fixer_summary = f"Migrated {len(patches)} file(s)" if patches else None
    return ProposedPatchBatch(
        patches=patches,
        wave_id=wave_id,
        fixer_summary=fixer_summary,
        api_mappings=api_mappings,
    )
