from pydantic import BaseModel, Field

from models.code_retriever import OccurrenceManifest
from models.input_layer import MigrationSpec
from models.migration_executor import ExecutionReport
from models.patching import PatchReview, ProposedPatchBatch
from models.research import ApiMigrationNote, TargetLibrary
from models.testing import TestEditRecord, TestRunSnapshot


class RoundProgress(BaseModel):
    """What one test round measured; the run moves forward when any of these sets a new best."""

    oracle_passed: int = 0
    suite_passed: int = 0
    collection_errors: int = 0
    remaining_removed: int | None = None


class Blackboard(BaseModel):
    spec: MigrationSpec
    baseline: TestRunSnapshot | None = None

    manifest: OccurrenceManifest | None = None
    reviewed_manifest: OccurrenceManifest | None = None
    remaining_removed: int | None = None
    knowledge: list[ApiMigrationNote] = Field(default_factory=list)
    research_unavailable: int = 0
    target_libraries: list[TargetLibrary] = Field(default_factory=list)
    target_packages_dir: str | None = None
    target_inspection_note: str | None = None
    installed_distributions: list[str] | None = None
    nonexistent_target_members: list[str] = Field(default_factory=list)

    proposed: ProposedPatchBatch | None = None
    last_review: PatchReview | None = None
    last_apply: ExecutionReport | None = None
    last_test: TestRunSnapshot | None = None
    test_edit_log: list[TestEditRecord] = Field(default_factory=list)

    fixer_directives: str | None = None
    fixer_round_calls: list[int] = Field(default_factory=list)
    reviewer_pass_calls: list[int] = Field(default_factory=list)
    oracle_passes: list[int] = Field(default_factory=list)
    round_progress: list[RoundProgress] = Field(default_factory=list)
    running_subagent: str | None = None
    stop_reason: str | None = None
    review_bypassed: bool = False
    wave: int = 0
    reviewer_rounds: int = 0
    fixer_iterations: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
