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
)
from .code_migrator import (
    FilePatch,
    MigrationPlan,
)
from .migration_executor import (
    PatchResult,
    ExecutionReport,
)
from .migration_validator import (
    TestFailure,
    ValidationReport,
)
from .research import ApiMigrationNote, ResearchDigest
from .patching import (
    PatchReview,
    PatchReviewItem,
    ProposedPatch,
    ProposedPatchBatch,
)
from .testing import TestRunSnapshot
from .blackboard import Blackboard
from .outcome import MigrationOutcome

__all__ = [
    "SBOMComponent",
    "VersionChange",
    "SBOM",
    "SBOMDiff",
    "MigrationSpec",
    "CodeOccurrence",
    "OccurrenceManifest",
    "FilePatch",
    "MigrationPlan",
    "PatchResult",
    "ExecutionReport",
    "TestFailure",
    "ValidationReport",
    "ApiMigrationNote",
    "ResearchDigest",
    "ProposedPatch",
    "ProposedPatchBatch",
    "PatchReview",
    "PatchReviewItem",
    "TestRunSnapshot",
    "Blackboard",
    "MigrationOutcome",
]
