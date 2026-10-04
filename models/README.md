# Models

Pydantic types for the migration pipeline.

## Layout

- **`input_layer/`** — `MigrationSpec`, SBOM types. `MigrationSpec.scan_paths` limits the CodeQL scan to repo-relative directories (`covers(path)`); `round_test_command` replaces `test_command` in the retry rounds after an apply (a study runs a shortened suite there), while the baseline always runs `test_command`.
- **`code_retriever/`** — `CodeOccurrence`, `OccurrenceManifest`.
- **`research/`** — `ApiMigrationNote`, `ResearchDigest`.
- **`patching/`** — `ProposedPatch`, `ProposedPatchBatch`, `PatchReview`.
- **`migration_executor/`** — `PatchResult`, `ExecutionReport`.
- **`testing/`** — `TestFailure`, `TestRunSnapshot` (`collection_errors`, `failure_kind` for pytest collection vs executed test failures).
- **`blackboard.py`** — Shared orchestrator state.
- **`outcome.py`** — `MigrationOutcome` from `run_pipeline`.

Merge helpers: [`graph/blackboard_utils.py`](../graph/blackboard_utils.py).
