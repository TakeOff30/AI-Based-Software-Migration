# Graph

The pipeline is a LangGraph workflow with one agent in charge: the orchestrator. It does not edit code
itself. It calls four subagents as tools (code reviewer, web search, fixer, patch reviewer) and reads
their results from a shared `Blackboard`. Everything that does not need a model (applying patches,
running tests, scanning with CodeQL, guarding test files) runs as plain code, so the agents only spend
calls on decisions.

## Workflow (`orchestrator_graph.py`)

`orchestrator_workflow` runs `baseline_tests` -> `target_library` -> `deep_orchestrator` -> END. `main.py`
invokes it:

```python
board = Blackboard(spec=spec)
final = orchestrator_workflow.invoke({"blackboard": board.model_dump(mode="json")})
outcome = final.get("outcome")
```

- `baseline_blackboard_node.py`: runs the tests once before any change and stores the result as
  `board.baseline`. It never sets `last_test`, which means "a patch was tested".
- `target_library_node.py`: substitutions only. It reads the target libraries out of the test
  environment (`spec.environment_image`, else `spec.python_executable`) through
  `tools/target_inspection.py`, so every agent knows the real import roots and API of the installed
  version. It saves each surface beside the repository (`.<repo>.target_libraries/`), keeps a
  `TargetLibrary` on the board with a 6,000 character listing for the fixer and a 2,500 character one
  for the orchestrator, and registers the copied files as a read-only view (`tools/installed_packages.py`).
  A missing library or a failed inspection goes into `target_inspection_note`; with
  `spec.require_target_inspection` it raises `TargetInspectionError` before any LLM call.

## Orchestrator

- `deep_orchestrator.py`: builds the agent with `create_deep_agent` and runs it. The first message
  (`build_orchestrator_initial_message`) states the migration, the budget and, for a substitution, the
  target libraries. The model sees only its own tools and prompt (`OfferedTools`, `OwnSystemPrompt` from
  `utils/agent_middleware.py`). Transient provider errors are retried by `invoke_with_provider_retry`,
  and a tool call the provider cannot parse gets a repair turn (`_invoke_orchestrator_with_tool_call_repair`).
  When the agent stops with work left (`pending_work`) and budget left, the run is resumed with a message
  naming the pending step. `derive_migration_outcome` builds the `MigrationOutcome`. Handlers passed under
  `configurable.study_callbacks` join the pipeline callbacks and reach every subagent.
- `orchestrator_tools.py`: `OrchestratorToolContext` holds the tools the orchestrator is offered:
  `read_blackboard_status`, `run_code_reviewer`, `run_web_search`, `run_fixer`, `run_patch_reviewer`.
  Each `run_*` takes `orchestrator_instructions`. `run_fixer` refuses a round when the budget reserve
  would be broken. `run_patch_reviewer` applies an approved batch (or the approved part of a `revise`),
  rescans and runs the tests. `BudgetExceeded` from a subagent is re-raised, so the run ends with the
  budget outcome.
- `orchestrator_delegate.py`: `invoke_web_search`, `invoke_fixer` and `invoke_patch_reviewer` build each
  subagent's task from the board and run it. The web search agent and the patch reviewer answer through
  an ordinary tool named after their schema (`_answer_tool`), which validates the answer and returns
  errors to the model. When an agent hits its step limit without an answer,
  `_invoke_agent_with_structured_repair` closes the open tool calls and asks once for the answer.
- `subagent_results.py`, `structured_output.py`, `pipeline_errors.py`: formatting of task messages,
  lenient parsing of structured answers, and the `SubagentOutputError` / `SubagentPreconditionError`
  responses.
- `blackboard_sync.py`, `blackboard_utils.py`: merge subagent results onto the board (`merge_manifest`,
  `merge_research`, `merge_proposed`, `merge_patch_review`).

## Subagents (`subagents/`, `subgraphs/`)

- `subagents/fixer.py` and `subgraphs/fixer_graph.py`: the fixer proposes patches. `build_fixer_task`
  sends the manifest, the last test run, the directives, the lines edited in the last round and, for a
  substitution, the target library listing. The graph runs `parse_task` -> `propose_patches` ->
  `format_batch`. The agent works on a `tools/staged_workspace.StagedWorkspace`, so it sees its own edits.
  A round is capped by `ModelCallCap`; the last 6 calls are held back for a repair turn that asks for edits
  from what was read. `RepeatedFailingCallGuard` blocks a call that already failed 3 times. A batch the
  reviewer sent back is staged again at the start of the next round (`stage_carry_over`).
- `subagents/web_search.py`: `WebSearchToolContext` gives the agent `web_search`, `read_page`,
  `fetch_changelog` (version migrations only) and `read_package_readme` (when the target release is known),
  each with a hard budget per handoff. A repeated query returns `duplicate_query`, and consecutive searches
  no engine answered return `search_unavailable`. `run_web_search` reports `research_unavailable` when no
  search was answered.
- `subagents/patch_reviewer.py`: reviews a batch with `read_file` and `grep_pattern` on the target
  repository. `build_trivial_patch_review` approves small batches without an LLM call.
- `migrator_findings.py`: collects the fixer's edits and builds the `ProposedPatchBatch`
  (`build_proposed_patch_batch`), one patch per changed file. An empty batch carries a reason
  (`classify_fixer_zero_patch_reason`).

## Code review and API status

- `codeql_code_reviewer.py`: `invoke_codeql_code_reviewer` builds a CodeQL database of the target
  repository and queries every changed package (`scan_targets`), folding rows with
  `utils/code_retrieval.dedupe_and_cap`. On an interpreter upgrade it also queries the stdlib modules the
  repository imports. Rows outside `spec.scan_paths` are dropped. Under `test_edit_policy = "harness_only"`
  rows in test files go to `manifest.test_occurrences`. `rescan_after_apply` repeats the scan on the patched
  tree and reports what is left.
- `stdlib_scan.py`: `StdlibScanPlanner` picks the stdlib modules worth querying.
- `test_companions.py`: `TestCompanionFinder` finds test dependencies that require a removed package
  (for example `responses` for `requests`). Their uses in test code are added as harness rows.
- `api_status.py`: `ApiStatusAnnotator` marks each manifest row `removed`, `kept` or `unknown` by
  resolving its API path in the package surface at the old and the new version. Every use of a package
  the migration removes or replaces is `removed`. `InterpreterJudge` judges stdlib rows.
  `describe_parameter_change` flags parameters that were renamed, removed, made keyword only or made
  required.
- `target_member_check.py`: after each apply, `with_target_member_check` checks the patched Python files
  against the saved target surfaces and reports imports of members that do not exist
  (`board.nonexistent_target_members`).
- `manifest_prompt.py`: `ManifestPromptRenderer` folds the manifest to one line per file and member for
  the fixer and the reviewer, `removed` first, with test harness rows under their own heading.

## Applying patches and tests

- `utils.py`: `apply_approved_batch_and_run_tests` and `apply_approved_part_and_run_tests` apply patches
  (each through the test edit gate), rescan and run the tests; a failed apply rolls back.
  `run_budget_exhaustion_fallback` applies a `revise` batch once when fixer iterations are spent.
  `build_test_run_snapshot` parses counts, failures and collection errors from the whole output, and
  `summarize_test_snapshot` is the short form subagents get.
- `test_feedback.py`: splits a round's output into the oracle part and the project suite (the
  `=== oracle: ... ===` and `=== project test suite ===` markers) and builds short tracebacks.
- `surefire_output.py`: the same for Maven, from Surefire and javac output.
- `test_edit_gate.py`: `TestEditGate.guard` is the only place a test file edit is applied, refused or
  reverted. It always refuses `.git`, `spec.protected_test_paths` and pytest configuration. Under
  `test_edit_policy = "forbid"` (default) no test file is changed; under `"harness_only"` a test source
  edit is kept only if the oracle and the harness checks pass. Every verdict is logged on
  `board.test_edit_log`.
- `oracle/`: the oracle check. `OracleChecker.compare` requires every old test to keep its parametrized
  cases and its asserts (compared as fingerprints, where calls into the library become holes, so an API
  swap passes and a changed expected value does not). `PythonOracleChecker` and `JavaOracleChecker`
  implement it; `checker_for` picks one. `PythonStandInChecker` refuses harness edits that only a fake of
  the library would need (`sys.modules` writes, module stubs, global patches, new pytest hooks).

## Round control

`utils/budget_tracker.BudgetTracker` decides whether a fixer round may run:

```
run_fixer:
    budget spent                           -> BudgetExceeded
    NO_PROGRESS_ROUNDS test rounds without a new best  -> NoProgress
    remaining calls - reserve < 5          -> refused (budget_reserve)
    else run with cap = min(FIXER_ROUND_MAX_CALLS, remaining - reserve)
run_patch_reviewer -> review, apply, rescan, test round
```

The orchestrator sees this through `BudgetTracker.status()` in every tool response.

## Web research cache (`web_research_cache.py`)

`configure_web_research_from_env` routes searches, pages and changelogs through one `SnapshotStore`, so a
run can be recorded and replayed. In replay a missing lookup returns `not_recorded`, never a live call.

## Settings

| Env var | Default | Effect |
|---------|---------|--------|
| `ORCHESTRATOR_RECURSION_LIMIT` | 64 (min 24) | orchestrator graph steps |
| `ORCHESTRATOR_MAX_RESUMES` | 2 | resumes after an early stop with work pending |
| `ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS` | 2 | repair turns for a malformed tool call |
| `ORCHESTRATOR_NUM_PREDICT` | 32768 | orchestrator output cap (`none` / `off` disables) |
| `FIXER_NUM_PREDICT` | 32768 | fixer output cap |
| `CODE_MIGRATOR_RECURSION_LIMIT` | 40 (min 12) | fixer graph steps per pass |
| `FIXER_EMPTY_REPLY_RETRIES` | 2 | nudges after an empty fixer reply |
| `PATCH_REVIEWER_NUM_PREDICT` | 32768 | reviewer output cap |
| `PATCH_REVIEWER_RECURSION_LIMIT` | 16 (min 12) | reviewer graph steps |
| `PATCH_REVIEWER_FAST_PATH_MAX_PATCHES` | 6 | largest batch approved without an LLM call |
| `PATCH_REVIEWER_FAST_PATH_MAX_DIFF_LINES` | 20 | most changed lines per patch on the fast path |
| `WEB_SEARCH_NUM_PREDICT` | 32768 | web search output cap |
| `WEB_SEARCH_RECURSION_LIMIT` | 16 (min 12) | web search graph steps |
| `WEB_SEARCH_MAX_SEARCHES` | 6 | searches per handoff |
| `WEB_SEARCH_MAX_PAGES` | 3 | page and changelog reads per handoff |
| `WEB_SEARCH_MAX_CONSECUTIVE_ERRORS` | 2 | unanswered searches before `search_unavailable` |
| `WEB_SEARCH_PAGE_MAX_CHARS` | 12000 | characters per page window or changelog excerpt |
| `WEB_SEARCH_CACHE_MODE` | `live` | `live`, `record` or `replay` |
| `WEB_SEARCH_CACHE_DIR` | `snapshots` | root of the web search snapshot |
| `CODEQL_OUTPUT_DIR` | temp folder | where the CodeQL database is written (kept when set) |
| `CANDIDATE_RETRIEVAL_SNAPSHOT_DIR` | `./snapshots` | where package API surfaces are recorded |

The budget, provider and timeout settings are in `utils/README.md`; the tool settings in `tools/README.md`.
