import pytest
from pydantic import ValidationError

from graph.blackboard_utils import (
    dedupe_migration_notes,
    merge_manifest,
    merge_research,
    normalize_occurrence_ids,
)
from models import (
    ApiMigrationNote,
    Blackboard,
    CodeOccurrence,
    MigrationOutcome,
    OccurrenceManifest,
    ResearchDigest,
)
from tests.conftest import minimal_migration_spec


def test_occurrence_manifest_complete_requires_empty_uncovered():
    with pytest.raises(ValidationError):
        OccurrenceManifest(
            occurrences=[],
            search_summary="done",
            empty=True,
            coverage="complete",
            uncovered_packages=["pandas"],
        )


def test_normalize_occurrence_ids_assigns_stable_ids():
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path="/app/a.py",
                line_start=10,
                line_end=10,
                snippet="x",
                package_name="pkg",
                api_call="fn",
            )
        ],
        search_summary="s",
        empty=False,
        coverage="partial",
    )
    out = normalize_occurrence_ids(manifest)
    assert out.occurrences[0].id == "/app/a.py:10"


def test_dedupe_migration_notes():
    note = ApiMigrationNote(
        package_name="pandas",
        breaking_change="removed append",
        source="https://example.com",
    )
    merged = dedupe_migration_notes([note, note])
    assert len(merged) == 1


def test_merge_research_dedupes_on_blackboard():
    board = Blackboard(spec=minimal_migration_spec())
    note = ApiMigrationNote(
        package_name="pandas",
        breaking_change="removed append",
        source="https://example.com",
    )
    digest = ResearchDigest(notes=[note], summary="s1")
    merge_research(board, digest)
    merge_research(board, digest)
    assert len(board.knowledge) == 1


def test_merge_manifest_sets_manifest_and_ids():
    board = Blackboard(spec=minimal_migration_spec())
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path="b.py",
                line_start=1,
                line_end=2,
                snippet="y",
                package_name="numpy",
                api_call="array",
            )
        ],
        search_summary="found",
        empty=False,
        coverage="partial",
        uncovered_packages=["scipy"],
    )
    merge_manifest(board, manifest)
    assert board.manifest is not None
    assert board.manifest.occurrences[0].id == "b.py:1"
    assert board.manifest.uncovered_packages == ["scipy"]


def test_migration_outcome_abort_fields():
    outcome = MigrationOutcome(
        status="abort",
        tests_passed=False,
        abort_reason="cap",
        wave=1,
        reviewer_rounds=0,
        fixer_iterations=5,
        llm_calls=100,
        budget_exceeded="llm_calls",
    )
    assert outcome.budget_exceeded == "llm_calls"
