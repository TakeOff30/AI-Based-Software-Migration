# Models

The Pydantic types the pipeline passes between its nodes, agents and the evaluation. Everything is exported from `models/__init__.py`.

- `input_layer/`: the description of a migration. `SBOM` reads a CycloneDX file, `SBOMDiff` compares two of them, and `MigrationSpec` is the task the pipeline runs: migration type, ecosystem, repository paths, test command, test edit policy and, for a substitution, the source and target libraries.
- `code_retriever/`: `CodeOccurrence` and `OccurrenceManifest`, the uses of the changed packages that the CodeQL code reviewer found, each with its `api_status`.
- `research/`: what the web-search agent returns (`ApiMigrationNote`, `ResearchDigest`) and the API of a target library as installed in the test environment (`TargetLibrarySurface`, `TargetLibrary`).
- `patching/`: `ProposedPatch` and `ProposedPatchBatch` from the fixer, `PatchReview` from the patch reviewer.
- `migration_executor/`: `PatchResult` and `ExecutionReport`, the result of applying a batch.
- `testing/`: `TestRunSnapshot` and `TestFailure` for every test run, and `TestEditRecord` for every patch that touches a test file.
- `blackboard.py`: `Blackboard`, the state all nodes and agents share during a run.
- `outcome.py`: `MigrationOutcome`, the final status of a run with its budget figures.
- `pipeline_outcome.py`: `PipelineOutcome`, what `main.run_pipeline` returns to the evaluation: the outcome, the manifest, the duration and the test edits.

The helpers that merge agent answers into the blackboard are in [`graph/blackboard_utils.py`](../graph/blackboard_utils.py).
