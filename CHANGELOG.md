# Changelog

## Unreleased

### Added

- **Deterministic post-review validation:** `run_patch_reviewer` now automatically applies approved patches and runs tests via `apply_approved_batch_and_run_tests` before returning to the orchestrator; apply/test failures set `fixer_directives` and `last_test` for the next fixer wave.
- **Multi-provider LLM:** switch backends via `LLM_PROVIDER` (`ollama`, `vllm`, `openrouter`) and `pipeline.toml` `[llm]`; `make_chat_model()` returns ChatOllama or ChatOpenAI (OpenAI-compatible for vLLM/OpenRouter). `make_chat_ollama()` kept as a deprecated alias.

### Fixed

- **Orchestrator tool-call recovery:** provider-side malformed tool-call JSON (Ollama `error parsing tool call`) and empty Ollama streams no longer abort the whole benchmark row on first failure; `deep_orchestrator` retries with a repair prompt up to `ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS` (default 2). Non-recoverable provider errors (e.g. insufficient memory) still fail fast.
- **Benchmark data:** corrected the `demorest/sdmpy` setup-script patch hunk (`+1,5` → `+1,6`) so `git apply` no longer drops `pip install pytest`, which caused baseline and post-apply test runs to fail with `No module named pytest`.

### Changed

- **Orchestrator tool surface:** removed LLM-facing `apply_approved_patches` and `run_tests_after_apply`; post-approval apply and test run inside `run_patch_reviewer`. Orchestrator prompt and seed message updated accordingly.
- **Orchestrator prompts:** expected workflow describes the usual fixer → patch review → apply → test path; code-review discipline avoids blind reviewer retries; handoffs should carry enough context for subagents (not shortened briefs).
- **Code reviewer prompt:** grep-first manifest building — use grep match text as snippets, read files only when needed, return manifest once changed packages are covered.
- **Orchestrator seed message:** includes `baseline_failures` (failing files, lines, error excerpts, output tail) when baseline tests did not pass.
- **Subagent prompts:** code reviewer and fixer migrator prompts now discourage repeated file reads and redundant searches so agents return sooner with grounded occurrences or `compute_diff` outputs.
- **prec@1 metrics:** `evaluation/metrics.py` normalizes git diff `a/` / `b/` path prefixes when parsing `agent_diff`, so line-level precision is computed against `gold_patch` (was always 0 when paths did not match).
- **Knowledge tool timeouts:** `web_search` runs DuckDuckGo in a thread with `TOOL_KNOWLEDGE_TIMEOUT_SECONDS` (default 45s); `fetch_changelog` uses `TOOL_HTTP_TIMEOUT_SECONDS` (default 15s) and truncates changelog HTML at `TOOL_CHANGELOG_MAX_BYTES` so web-search agents return structured errors instead of hanging.
- **LLM timeout config:** default httpx timeout for ChatOllama now comes from `pipeline.toml` `[budget].llm_timeout_seconds` (still overridable via `OLLAMA_LLM_TIMEOUT`).
- **Fixer failure loop:** compact `prior_proposed` summaries no longer crash `build_proposed_patch_batch` (`patches` defaults to `[]`); when the migrator skips `compute_diff`, inline edits are recovered from the final AIMessage and validated on disk; empty fixer waves return `reason` and `next_action` to the orchestrator; fixer migrator prompt states prose-only edits are ignored.
- **Pipeline simplification:** removed `FixerNoProgressError`, `PipelineNoProgress`, fingerprint loop-guards, and timeout-like no-progress heuristics; fixer migrator streams agent output and retains partial `compute_diff` results on `GraphRecursionError`; default `CODE_MIGRATOR_RECURSION_LIMIT` raised to 40; structured subagents get one inline repair turn on schema/parse failure (`orchestrator_delegate._invoke_agent_with_structured_repair`); orchestrator and fixer system prompts trimmed.
- **Fixer stream collection:** the migrator now streams the full conversation state (`stream_mode="values"`) instead of per-node update deltas, so the final short agent turn cannot drop earlier `compute_diff` `ToolMessage`s; this fixes `patches: 0` / `no_edits_proposed` despite successfully logged diffs.
- **Orchestrator owns the no-patch decision:** a 0-patch fixer wave no longer imposes `next_action` (previously hard-coded to `run_web_search`). `invoke_fixer` returns only a diagnostic `reason` (`no_edits_proposed`, `edits_unmatched_on_disk`, `inline_edits_unmatched_on_disk`); the orchestrator prompt now instructs the model to decide between re-running the fixer with firmer instructions, running web search, or accepting a no-op based on the blackboard state.

- **Evaluation harness:** TimeMachine benchmark patches are applied with `git apply -p0 --whitespace=nowarn` so nested paths (e.g. `docs/requirements.txt`) are not mis-resolved; apply failures include verbose `git` stderr. Poetry task Dockerfiles that inject a `[[tool.poetry.source]]` mirror block now run `rm -f poetry.lock && poetry lock --no-interaction` before the setup script (fixes empty legacy locks after the benchmark patch, e.g. `miracle2k/k8s-snapshots`). Setup scripts in `evaluation/data/timemachine-bench-verified.jsonl` for `demorest/sdmpy` and `joway/lemon` use explicit `pip install` plus `--no-deps` so image builds do not fail with pip hash mismatches on the time-pinned PyPI mirror. Post-pipeline docker verification is skipped when the pipeline already reported passing tests (avoids a duplicate `docker run` that could hang the benchmark loop).
- **Test result reporting:** pytest collection failures are detected (`collection_errors`, `failure_kind=collection`); `run_tests_after_apply` returns an explicit `summary`, `output_tail`, and `next_action` so the orchestrator cannot treat `0/0` counts as success.
- **Orchestrator handoffs:** all `run_*` subagent tools accept `orchestrator_instructions`; delegate builds a two-part HumanMessage (orchestrator brief + blackboard JSON) via `format_subagent_task_message`; structured subagent errors use `invalid_subagent_output`, `precondition_failed`, and `subagent_failure`.
- **Orchestrator seed prompt:** removed duplicated full task JSON examples from `build_orchestrator_initial_message`; fixer `prior_proposed` is summarized (paths/count only) in `build_fixer_task`.
- **Step 3 timeout and validation fixes:** default `OLLAMA_LLM_TIMEOUT=180` in `make_chat_ollama()`; fixer `FIXER_NUM_PREDICT` (default 4096); lower default `CODE_MIGRATOR_RECURSION_LIMIT` (20) and `PATCH_REVIEWER_RECURSION_LIMIT` (16); patch reviewer fast path widened (6 patches, 20 changed lines, manifest scope); `_structured_from_agent_result` ignores tool messages; orchestrator blocks repeated `run_patch_reviewer()` failures on the same wave and skips review when no patches exist.
- **Test suite:** consolidated `evaluation/tests/` into unit tests; removed observability-only and prompt-string tests; trimmed redundant cases; shared `migration_spec` / `source_target_dirs` fixtures in `tests/conftest.py`; grouped 20 modules into five domain files (`test_tools`, `test_subagents`, `test_pipeline`, `test_evaluation`, `test_utils`); dropped unused `pytest-asyncio` dev dependency.

### Added

- **Budget and recursion handling:** optional `OLLAMA_DISABLE_STREAMING_FOR_AGENTS` for non-streaming ChatOllama; orchestrator `GraphRecursionError` stops the run and derives outcome from the blackboard (with budget-exhaustion fallback when configured).
- **Budget exhaustion fallback:** when fixer iterations are exhausted while patch review is still `revise`, the pipeline applies the latest proposed batch once, runs tests, and records success if tests pass (`graph/utils.run_budget_exhaustion_fallback`).
- **Patch reviewer fast path:** trivial batches (default ≤2 patches, ≤30 diff lines each) skip the LLM reviewer and auto-approve (`build_trivial_patch_review`).
- **Ollama LLM limits:** optional `OLLAMA_LLM_TIMEOUT` for all agents; `PATCH_REVIEWER_NUM_PREDICT` caps generated tokens for patch-reviewer only.
- **Pipeline observability:** `utils/pipeline_callbacks.py` (`PipelineEventCallbackHandler`, `build_pipeline_callbacks`) logs every LLM call, tool invocation, and subagent handoff to `logs/run_*.log`; wired through `deep_orchestrator` invoke config so nested subagents inherit callbacks; handoff merge lines in `blackboard_sync.py`; baseline test summary in `baseline_blackboard_node.py`; LangSmith env vars documented in `.env.example`.
- **Blackboard data model (refactor step 1):** `Blackboard`, `MigrationOutcome`, `ApiMigrationNote`, `ResearchDigest`, `ProposedPatch` / `ProposedPatchBatch`, `PatchReview`, `TestRunSnapshot`; extended `OccurrenceManifest` (`coverage`, `uncovered_packages`) and `CodeOccurrence.id`; merge helpers in `graph/blackboard_utils.py`.
- **Pipeline budgets (refactor step 2):** `utils/budget_tracker.py` enforces `max_llm_calls` / `max_fixer_iterations` (defaults 100 / 5 from `pipeline.toml` `[budget]` or env); `BudgetExceeded` → `MigrationOutcome` abort; `LlmCallBudgetHandler` via `build_pipeline_callbacks(budget_tracker=…)` on invoke config.
- **Deep Agents dependency (refactor step 3):** `deepagents>=0.5.3` (resolved 0.6.3).
- **Code reviewer subagent (refactor step 4):** `graph/subagents/code_reviewer.py` with `response_format=OccurrenceManifest`, `system_prompts/code_reviewer.md`, and `apply_code_reviewer_result` for task JSON → blackboard.
- **Web search + patch reviewer subagents (refactor step 5):** `graph/subagents/web_search.py`, `patch_reviewer.py`; `merge_patch_review` sets `fixer_directives` on `revise`.
- **Fixer compiled subgraph (refactor step 6):** `graph/subgraphs/fixer_graph.py` (`parse_task` → `propose_patches` → `format_batch`); `graph/subagents/fixer.py` `CompiledSubAgent` + `apply_fixer_result`; fixer migrator tools limited to `read_file` / `compute_diff`.
- **Deep orchestrator (refactor step 7):** `graph/deep_orchestrator.py`, `orchestrator_graph.py` (`baseline_tests` → `deep_orchestrator`); `task` sync via `blackboard_sync.py`; deterministic `apply_approved_patches` / `run_tests_after_apply` tools; GP subagent disabled via harness profile.
- **Eval outcome adapter (refactor step 8):** `main.run_pipeline` returns `MigrationOutcome` via `orchestrator_workflow`; `timemachine_runner` uses `outcome.status == "success"` and appends budget fields to JSONL; `evaluation/metrics.py` unchanged.
- **Partial fixer edits:** `compute_diff` accepts `file_path` + `old_string`/`new_string` (reads disk, no session state); `build_proposed_patch_batch` merges multiple partial edits per file and dedupes repeats.
- **Removed legacy linear pipeline:** deleted `pipeline_graph`, retriever/migrator/validator nodes, `PipelineState`, `MigrationPlan`/`FilePatch`, `ValidationReport`, legacy prompts and tests; patch apply lives in `graph/utils.py`.

### Changed

- **Fixer migrator:** partial edits via `compute_diff(file_path, old_string, new_string)`; batch builder merges edits per file on disk.
- **Fixer batch assembly:** `format_batch_node` builds `ProposedPatchBatch` deterministically from migrator edit tool outputs (`graph/migrator_findings.build_proposed_patch_batch`); removes LLM formatter step per fixer wave.
- **Patch apply:** `apply_diff` uses basename headers with `patch -p0`, backs up file content before apply, and restores on failure.
- **Apply error feedback:** `apply_approved_patches` returns per-file errors and sets `fixer_directives` when apply fails; orchestrator prompt directs fixer retry instead of re-apply.
- **Test-file patches:** scoped import/API compatibility patches allowed via approved apply path; direct `write_file` to tests still blocked.
- **Observability:** removed AgentOps dependency; LangSmith is the optional external trace UI alongside local run logs.
- **Graph / tools cleanup:** shared pipeline/agent helpers consolidated in **`utils/agent_utils.py`** (`tool_guard`, `make_chat_ollama`, message/tool parsing, `extract_last_valid_json`); shorter docstrings on `tools/filesystem.py` and `tools/execution.py` (corrected `run_tests` description); `grep_pattern` reports 1-based `line_number`; shared test factories in `tests/conftest.py`.

### Removed

- **Migration report tools:** removed `tools/reporting.py` (`save_report`, `append_report_section`) and agent wiring; pipeline state lives on the blackboard and in run logs only (avoids LLM-authored report paths under `workspace/AI-Based-Software-Migration/`).
- **Google ADK pipeline:** removed the unused `agents/` package, ADK-only helpers (`utils/callbacks`, `utils/llm_factory`), `google-adk` / direct `litellm` dependencies, and the `root_agent` system prompt. Runtime is LangGraph + LangChain `ChatOllama` only (see README). Docker image no longer copies `agents/`. `.env.example` documents `MODEL` / `OLLAMA_BASE_URL` for graph nodes.

### Fixed

- **Orchestrator tools:** docstrings on `OrchestratorToolContext` methods so `StructuredTool.from_function` no longer raises at deep-orchestrator startup.
- **Pipeline logs:** removed duplicate post-run tool/message replay; callbacks are the single source of truth during invoke, with one `FINAL RESP` line at the end; delegate subagents inherit parent callbacks and `lc_agent_name` labels; graph node logs use compact `blackboard_summary`; pipeline phases use `BEGIN`/`COMPLETE` section markers; subagent handoffs log explicit `HANDOFF START`/`HANDOFF END` banners.
- **Code reviewer / grep:** `grep_pattern` accepts `py` or `.py` in `file_extensions`; task JSON includes `resolved_paths`; prompts guide container paths and single-JSON task briefs.
- **Orchestrator subagents:** `run_code_reviewer` / `run_web_search` / `run_fixer` / `run_patch_reviewer` tools invoke subagents with built-in task JSON (`graph/orchestrator_delegate.py`); `task` tool excluded from harness; fixer `parse_task` uses `extract_first_json_object` for trailing prose (fixes `JSONDecodeError: Extra data`).
- **Unit tests:** `tests/conftest.py` sets a default `MODEL` so graph modules import during collection; `list_files` tests now match the shallow directory-listing API.
