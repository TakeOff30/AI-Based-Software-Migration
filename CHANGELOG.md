# Changelog

## Unreleased

### Added

- **Pipeline observability:** `utils/pipeline_callbacks.py` (`PipelineEventCallbackHandler`, `build_pipeline_callbacks`) logs every LLM call, tool invocation, and subagent handoff to `logs/run_*.log`; wired through `deep_orchestrator` invoke config so nested subagents inherit callbacks; handoff merge lines in `blackboard_sync.py`; baseline test summary in `baseline_blackboard_node.py`; LangSmith env vars documented in `.env.example`.
- **Blackboard data model (refactor step 1):** `Blackboard`, `MigrationOutcome`, `ApiMigrationNote`, `ResearchDigest`, `ProposedPatch` / `ProposedPatchBatch`, `PatchReview`, `TestRunSnapshot`; extended `OccurrenceManifest` (`coverage`, `uncovered_packages`) and `CodeOccurrence.id`; merge helpers in `graph/blackboard_utils.py`.
- **Pipeline budgets (refactor step 2):** `utils/budget_tracker.py` enforces `max_llm_calls` / `max_fixer_iterations` (defaults 100 / 5 from `pipeline.toml` `[budget]` or env); `BudgetExceeded` → `MigrationOutcome` abort; `LlmCallBudgetHandler` via `build_pipeline_callbacks(budget_tracker=…)` on invoke config.
- **Deep Agents dependency (refactor step 3):** `deepagents>=0.5.3` (resolved 0.6.3).
- **Code reviewer subagent (refactor step 4):** `graph/subagents/code_reviewer.py` with `response_format=OccurrenceManifest`, `system_prompts/code_reviewer.md`, and `apply_code_reviewer_result` for task JSON → blackboard.
- **Web search + patch reviewer subagents (refactor step 5):** `graph/subagents/web_search.py`, `patch_reviewer.py`; `merge_patch_review` sets `fixer_directives` on `revise`.
- **Fixer compiled subgraph (refactor step 6):** `graph/subgraphs/fixer_graph.py` (`parse_task` → `propose_patches` → `format_batch`); `graph/subagents/fixer.py` `CompiledSubAgent` + `apply_fixer_result`; fixer migrator tools limited to `read_file` / `compute_diff`.
- **Deep orchestrator (refactor step 7):** `graph/deep_orchestrator.py`, `orchestrator_graph.py` (`baseline_tests` → `deep_orchestrator`); `task` sync via `blackboard_sync.py`; deterministic `apply_approved_patches` / `run_tests_after_apply` tools; GP subagent disabled via harness profile.
- **Eval outcome adapter (refactor step 8):** `main.run_pipeline` returns `MigrationOutcome` via `orchestrator_workflow`; `timemachine_runner` uses `outcome.status == "success"` and appends budget fields to JSONL; `evaluation/metrics.py` unchanged.
- **Docs and tests (refactor step 9):** Root `README.md`, `graph/README.md`, `system_prompts/README.md`; `test_blackboard_sync.py`.
- **Removed legacy linear pipeline:** deleted `pipeline_graph`, retriever/migrator/validator nodes, `PipelineState`, `MigrationPlan`/`FilePatch`, `ValidationReport`, legacy prompts and tests; patch apply lives in `graph/utils.py`.

### Changed

- **Observability:** removed AgentOps dependency; LangSmith is the optional external trace UI alongside local run logs.
- **Graph / tools cleanup:** shared pipeline/agent helpers consolidated in **`utils/agent_utils.py`** (`tool_guard`, `make_chat_ollama`, message/tool parsing, `extract_last_valid_json`); shorter docstrings on `tools/filesystem.py` and `tools/execution.py` (corrected `run_tests` description); `grep_pattern` reports 1-based `line_number`; shared test factories in `tests/conftest.py`.

### Removed

- **Google ADK pipeline:** removed the unused `agents/` package, ADK-only helpers (`utils/callbacks`, `utils/llm_factory`), `google-adk` / direct `litellm` dependencies, and the `root_agent` system prompt. Runtime is LangGraph + LangChain `ChatOllama` only (see README). Docker image no longer copies `agents/`. `.env.example` documents `MODEL` / `OLLAMA_BASE_URL` for graph nodes.

### Fixed

- **Unit tests:** `tests/conftest.py` sets a default `MODEL` so graph modules import during collection; `list_files` tests now match the shallow directory-listing API.
