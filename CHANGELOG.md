# Changelog

## Unreleased

### Added

- **Blackboard data model (refactor step 1):** `Blackboard`, `MigrationOutcome`, `ApiMigrationNote`, `ResearchDigest`, `ProposedPatch` / `ProposedPatchBatch`, `PatchReview`, `TestRunSnapshot`; extended `OccurrenceManifest` (`coverage`, `uncovered_packages`) and `CodeOccurrence.id`; merge helpers in `graph/blackboard_utils.py`. Legacy `PipelineState` unchanged for the current graph.
- **Pipeline budgets (refactor step 2):** `utils/budget_tracker.py` enforces `max_llm_calls` / `max_fixer_iterations` (defaults 100 / 5 from `pipeline.toml` `[budget]` or env); `BudgetExceeded` → `MigrationOutcome` abort; optional `LlmCallBudgetHandler` via `make_chat_ollama(budget_tracker=…)`.
- **Deep Agents dependency (refactor step 3):** `deepagents>=0.5.3` (resolved 0.6.3).
- **Code reviewer subagent (refactor step 4):** `graph/subagents/code_reviewer.py` with `response_format=OccurrenceManifest`, `system_prompts/code_reviewer.md`, and `apply_code_reviewer_result` for task JSON → blackboard.
- **Web search + patch reviewer subagents (refactor step 5):** `graph/subagents/web_search.py`, `patch_reviewer.py`; `merge_patch_review` sets `fixer_directives` on `revise`.
- **Fixer compiled subgraph (refactor step 6):** `graph/subgraphs/fixer_graph.py` (`parse_task` → `propose_patches` → `format_batch`); `graph/subagents/fixer.py` `CompiledSubAgent` + `apply_fixer_result`; fixer migrator tools limited to `read_file` / `compute_diff`.
- **Deep orchestrator (refactor step 7):** `graph/deep_orchestrator.py`, `orchestrator_graph.py` (`baseline_tests` → `deep_orchestrator`); `task` sync via `blackboard_sync.py`; deterministic `apply_approved_patches` / `run_tests_after_apply` tools; GP subagent disabled via harness profile.
- **Eval outcome adapter (refactor step 8):** `main.run_pipeline` returns `MigrationOutcome` via `orchestrator_workflow`; `timemachine_runner` uses `outcome.status == "success"` and appends budget fields to JSONL; `evaluation/metrics.py` unchanged.

### Changed

- **Retriever findings tuning:** truncation and fallback limits live in configurable `[retriever_findings]` (`pipeline.toml`, loaded by `utils/retrieval_findings.py`). `graph/code_retriever_node.py` delegates to `collect_retriever_findings`; **`utils/agent_utils.py`** (`parse_tool_content`, `tool_content_as_dict`) parses LangChain’s Python-`repr` tool payloads after JSON decode fails.

- **Graph / tools cleanup:** shared pipeline/agent helpers consolidated in **`utils/agent_utils.py`** (`tool_guard`, `make_chat_ollama`, message/tool parsing, `extract_last_valid_json`); shorter docstrings on `tools/filesystem.py` and `tools/execution.py` (corrected `run_tests` description); `grep_pattern` reports 1-based `line_number`; shared test factories in `tests/conftest.py`.
- **`FilePatch` no longer includes `new_content`.** Patches are applied only via `unified_diff` in `execute_migration_node`, which removes the failure mode where a placeholder string (e.g. literal `"null"`) overwrote entire files. Migration plan and migration executor prompts were updated; unit tests construct patches with `compute_diff` only.

### Removed

- **Google ADK pipeline:** removed the unused `agents/` package, ADK-only helpers (`utils/callbacks`, `utils/llm_factory`), `google-adk` / direct `litellm` dependencies, and the `root_agent` system prompt. Runtime is LangGraph + LangChain `ChatOllama` only (see README). Docker image no longer copies `agents/`. `.env.example` documents `MODEL` / `OLLAMA_BASE_URL` for graph nodes.

### Fixed

- **Unit tests:** `tests/conftest.py` sets a default `MODEL` so graph modules import during collection; `list_files` tests now match the shallow directory-listing API.
