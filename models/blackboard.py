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
    #: Uses of the outgoing libraries left in scope after the round's rescan; None before any rescan.
    remaining_removed: int | None = None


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
    #: The substitution's target libraries as installed in the test environment (graph/target_library_node.py).
    target_libraries: list[TargetLibrary] = Field(default_factory=list)
    #: Read-only copy of the target distributions' files; None when they were not copied.
    target_packages_dir: str | None = None
    #: Why the target libraries are unknown or incomplete (not installed, inspection failed); None when all is known.
    target_inspection_note: str | None = None
    #: Lower-cased names of every distribution installed in the test environment; None when not inspected.
    installed_distributions: list[str] | None = None
    #: Uses of target-library members the installed version does not have, after the last apply.
    nonexistent_target_members: list[str] = Field(default_factory=list)

    proposed: ProposedPatchBatch | None = None
    last_review: PatchReview | None = None
    last_apply: ExecutionReport | None = None
    last_test: TestRunSnapshot | None = None
    #: Every test-file patch the test-edit gate saw, across waves.
    test_edit_log: list[TestEditRecord] = Field(default_factory=list)

    fixer_directives: str | None = None
    #: Model calls of each fixer round and of each patch review, measured by the orchestrator's tools.
    fixer_round_calls: list[int] = Field(default_factory=list)
    reviewer_pass_calls: list[int] = Field(default_factory=list)
    #: Oracle tests passed in each test round, in order (rounds whose output has an oracle section).
    oracle_passes: list[int] = Field(default_factory=list)
    #: The measures of each test round, in order; the no-progress stop reads them.
    round_progress: list[RoundProgress] = Field(default_factory=list)
    #: The `run_*` subagent running right now; recorded on an abort.
    running_subagent: str | None = None
    #: Set when the pipeline refused more work: "llm_reserve" (only the review reserve was left).
    stop_reason: str | None = None
    review_bypassed: bool = False
    wave: int = 0
    reviewer_rounds: int = 0
    fixer_iterations: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
