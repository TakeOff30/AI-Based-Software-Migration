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
from .pipeline_outcome import PipelineOutcome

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
    "PipelineOutcome",
]
