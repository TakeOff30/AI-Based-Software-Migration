from pydantic import BaseModel, Field

from models.code_retriever import OccurrenceManifest
from models.input_layer import MigrationSpec
from models.migration_executor import ExecutionReport
from models.patching import PatchReview, ProposedPatchBatch
from models.research import ApiMigrationNote
from models.testing import TestEditRecord, TestRunSnapshot


class Blackboard(BaseModel):
    spec: MigrationSpec
    baseline: TestRunSnapshot | None = None

    manifest: OccurrenceManifest | None = None
    #: The manifest at the first successful apply. Reviewer runs after that (a CodeQL
    #: rescan, a re-run agent) describe the patched tree; retrieval is measured on
    #: what the reviewer found before any edit.
    reviewed_manifest: OccurrenceManifest | None = None
    #: `removed` members still used after the last rescan; None until a rescan ran.
    remaining_removed: int | None = None
    knowledge: list[ApiMigrationNote] = Field(default_factory=list)
    #: Web-search handoffs in which no search was answered (blocked, timed out, unreachable).
    research_unavailable: int = 0

    proposed: ProposedPatchBatch | None = None
    last_review: PatchReview | None = None
    last_apply: ExecutionReport | None = None
    last_test: TestRunSnapshot | None = None
    #: Every test-file patch the test-edit gate saw, across waves.
    test_edit_log: list[TestEditRecord] = Field(default_factory=list)

    fixer_directives: str | None = None
    review_bypassed: bool = False
    wave: int = 0
    reviewer_rounds: int = 0
    fixer_iterations: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
