# Models

Pydantic types for the migration pipeline.

## Layout

- **`input_layer/`** — `MigrationSpec` (`test_edit_policy`: `forbid` default, or `harness_only`; see `graph/test_edit_gate.py`), SBOM types.
- **`code_retriever/`** — `CodeOccurrence`, `OccurrenceManifest` (`test_occurrences`: uses of the changed packages inside test code, filled only under `harness_only`; `test_companions`: `TestCompanion` packages the tests import that require a removed package).
- **`research/`** — `ApiMigrationNote`, `ResearchDigest`.
- **`patching/`** — `ProposedPatch`, `ProposedPatchBatch`, `PatchReview`.
- **`migration_executor/`** — `PatchResult` (`status` `rejected`: refused or reverted by the test-edit gate), `ExecutionReport`.
- **`testing/`** — `TestFailure`, `TestRunSnapshot` (`collection_errors`, `failure_kind` for pytest collection vs executed test failures), `TestEditRecord` (one test-file patch: wave, repo-relative path, verdict `accepted` / `rejected` / `forbidden`, reason codes, details, the proposed diff).
- **`blackboard.py`** — Shared orchestrator state; `test_edit_log` holds every `TestEditRecord`.
- **`outcome.py`** — `MigrationOutcome` from `run_pipeline`.
- **`pipeline_outcome.py`** — `PipelineOutcome` returned by `main.run_pipeline`; carries `test_edit_policy`, `test_edits` and the computed `test_edit_summary` (`edited_files`, `accepted`, `rejected`, `forbidden`, `by_reason`) the case study reports.

Merge helpers: [`graph/blackboard_utils.py`](../graph/blackboard_utils.py).
