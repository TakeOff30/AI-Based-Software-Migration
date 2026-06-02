# Models

Pydantic types for the migration pipeline.

## Layout

- **`input_layer/`** — `MigrationSpec`, SBOM types.
- **`code_retriever/`** — `CodeOccurrence`, `OccurrenceManifest`.
- **`research/`** — `ApiMigrationNote`, `ResearchDigest`.
- **`patching/`** — `ProposedPatch`, `ProposedPatchBatch`, `PatchReview`.
- **`migration_executor/`** — `PatchResult`, `ExecutionReport`.
- **`testing/`** — `TestFailure`, `TestRunSnapshot` (`collection_errors`, `failure_kind` for pytest collection vs executed test failures).
- **`blackboard.py`** — Shared orchestrator state.
- **`outcome.py`** — `MigrationOutcome` from `run_pipeline`.

Merge helpers: [`graph/blackboard_utils.py`](../graph/blackboard_utils.py).
