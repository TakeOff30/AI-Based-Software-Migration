from .input_layer import (
    SBOMComponent,
    VersionChange,
    SBOM,
    SBOMDiff,
    MigrationSpec,
)
from .code_retriever import (
    CodeOccurrence,
    OccurrenceManifest,
    TestCompanion,
)
from .migration_executor import (
    PatchResult,
    ExecutionReport,
)
from .research import ApiMigrationNote, ResearchDigest
from .patching import (
    PatchReview,
    PatchReviewItem,
    ProposedPatch,
    ProposedPatchBatch,
)
from .testing import TestFailure, TestRunSnapshot
from .blackboard import Blackboard, RoundProgress
from .outcome import MigrationOutcome
from .pipeline_outcome import PipelineOutcome

__all__ = [
    "SBOMComponent",
    "VersionChange",
    "SBOM",
    "SBOMDiff",
    "MigrationSpec",
    "CodeOccurrence",
    "OccurrenceManifest",
    "TestCompanion",
    "PatchResult",
    "ExecutionReport",
    "TestFailure",
    "ApiMigrationNote",
    "ResearchDigest",
    "ProposedPatch",
    "ProposedPatchBatch",
    "PatchReview",
    "PatchReviewItem",
    "TestRunSnapshot",
    "Blackboard",
    "RoundProgress",
    "MigrationOutcome",
    "PipelineOutcome",
]
