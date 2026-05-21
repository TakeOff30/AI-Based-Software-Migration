# Models

Pydantic types for the migration pipeline.

## Layout

- **`input_layer/`** — `MigrationSpec`, SBOM types (unchanged).
- **`code_retriever/`** — `CodeOccurrence`, `OccurrenceManifest` (discovery; includes `coverage` / `uncovered_packages`).
- **`research/`** — `ApiMigrationNote`, `ResearchDigest` (web-search subagent output).
- **`patching/`** — `ProposedPatch`, `ProposedPatchBatch`, `PatchReview` (fixer + pre-apply review).
- **`testing/`** — `TestRunSnapshot` (baseline / post-apply tests).
- **`blackboard.py`** — Shared pipeline state replacing `PipelineState` for the Deep Agents refactor.
- **`outcome.py`** — `MigrationOutcome` returned from `run_pipeline`.
- **`pipeline_state.py`** — Legacy graph state (deprecated; still used by current LangGraph nodes until migration).

## Blackboard

The orchestrator and subagents read/write slices of `Blackboard`. Merge helpers live in [`graph/blackboard_utils.py`](../graph/blackboard_utils.py).
