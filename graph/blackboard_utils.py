"""Merge subagent artifacts onto the pipeline blackboard."""

from __future__ import annotations

from models import Blackboard, CodeOccurrence, OccurrenceManifest, ResearchDigest
from models.patching import PatchReview
from models.research import ApiMigrationNote


def occurrence_id(occurrence: CodeOccurrence) -> str:
    if occurrence.id and occurrence.id.strip():
        return occurrence.id.strip()
    return f"{occurrence.file_path}:{occurrence.line_start}"


def normalize_occurrence_ids(manifest: OccurrenceManifest) -> OccurrenceManifest:
    updated: list[CodeOccurrence] = []
    for occ in manifest.occurrences:
        occ_id = occurrence_id(occ)
        if occ.id == occ_id:
            updated.append(occ)
        else:
            updated.append(occ.model_copy(update={"id": occ_id}))
    return manifest.model_copy(update={"occurrences": updated})


def _note_dedupe_key(note: ApiMigrationNote) -> tuple[str, str | None, str | None, str]:
    return (
        note.package_name,
        note.old_api,
        note.new_api,
        note.breaking_change,
    )


def dedupe_migration_notes(notes: list[ApiMigrationNote]) -> list[ApiMigrationNote]:
    seen: set[tuple[str, str | None, str | None, str]] = set()
    out: list[ApiMigrationNote] = []
    for note in notes:
        key = _note_dedupe_key(note)
        if key in seen:
            continue
        seen.add(key)
        out.append(note)
    return out


def merge_manifest(board: Blackboard, manifest: OccurrenceManifest) -> None:
    board.manifest = normalize_occurrence_ids(manifest)


def merge_research(board: Blackboard, digest: ResearchDigest) -> None:
    board.knowledge = dedupe_migration_notes([*board.knowledge, *digest.notes])


def merge_patch_review(board: Blackboard, review: PatchReview) -> None:
    board.last_review = review
    board.reviewer_rounds += 1
    if review.batch_decision != "revise":
        return
    tests_failing = board.last_test is not None and not board.last_test.passed
    if not tests_failing:
        return
    parts = [review.reviewer_summary.strip()] if review.reviewer_summary.strip() else []
    for item in review.items:
        if item.decision == "revise" and item.revise_instructions:
            parts.append(f"{item.file_path}: {item.revise_instructions}")
    board.fixer_directives = "\n".join(parts) if parts else review.reviewer_summary


def merge_proposed(board: Blackboard, batch) -> None:
    from models.patching import ProposedPatchBatch

    if not isinstance(batch, ProposedPatchBatch):
        batch = ProposedPatchBatch.model_validate(batch)
    board.proposed = batch
    board.wave = max(board.wave, batch.wave_id)
    board.last_review = None
