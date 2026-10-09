# Models

Pydantic types for the migration pipeline.

## Layout

- **`input_layer/`** — `MigrationSpec` (`test_edit_policy`: `forbid` default, or `harness_only`; see `graph/test_edit_gate.py`), SBOM types. `MigrationSpec.scan_paths` limits the CodeQL scan to repo-relative directories (`covers(path)`); `round_test_command` replaces `test_command` in the retry rounds after an apply (a study runs a shortened suite there), while the baseline always runs `test_command`. A substitution names two bundles, `source_libraries` (what goes) and `target_libraries` (what the developer picked to replace it), e.g. `requests`, `requests-oauthlib` → `httpx`, `oauthlib`; both are required for `migration_type='substitution'`. `SBOM.from_cyclonedx_json` reads the dependency graph: a component is `direct` when the project (`metadata.component`) lists it in `dependsOn` (None without a graph). `SBOMDiff.promoted` holds packages that were only transitive in the source SBOM and are direct in the target, at any version: the code must start using them (tweepy's `oauthlib`, reached before only through `requests-oauthlib`). They count in `all_changed_packages`, so web search covers them, and the orchestrator's substitution task lists them as `now_direct`.
- **`code_retriever/`** — `CodeOccurrence`, `OccurrenceManifest` (`test_occurrences`: uses of the changed packages inside test code, filled only under `harness_only`; `test_companions`: `TestCompanion` packages the tests import that require a removed package).
- **`research/`** — `ApiMigrationNote`, `ResearchDigest`. A note's `example` holds a few lines that call the new API, copied from the page in `source`; the fixer edits from it. The digest's `summary` is returned to the orchestrator, only the notes are kept on the blackboard. `research_digest_for(packages, modules)` builds a `ResearchDigest` whose notes may only name `packages` (an enum in the answer schema); its `accept()` drops a note whose `new_api` or `example` uses a module outside `modules` and the standard library, and says which (`ResearchDigest.accept()` keeps everything). The web-search agent of a substitution answers in it, with the target libraries, promoted and added packages and their import names; the answer tool tells the model what was dropped, so it can resubmit.
- **`patching/`** — `ProposedPatch`, `ProposedPatchBatch`, `PatchReview`.
- **`migration_executor/`** — `PatchResult` (`status` `rejected`: refused or reverted by the test-edit gate), `ExecutionReport`.
- **`testing/`** — `TestFailure`, `TestRunSnapshot` (`collection_errors`, `failure_kind` for pytest collection vs executed test failures), `TestEditRecord` (one test-file patch: wave, repo-relative path, verdict `accepted` / `rejected` / `forbidden`, reason codes, details, the proposed diff).
- **`blackboard.py`** — Shared orchestrator state; `test_edit_log` holds every `TestEditRecord`.
- **`outcome.py`** — `MigrationOutcome` from `run_pipeline`.
- **`pipeline_outcome.py`** — `PipelineOutcome` returned by `main.run_pipeline`; carries `test_edit_policy`, `test_edits` and the computed `test_edit_summary` (`edited_files`, `accepted`, `rejected`, `forbidden`, `by_reason`) the case study reports.

Merge helpers: [`graph/blackboard_utils.py`](../graph/blackboard_utils.py).
