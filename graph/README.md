# Graph

LangGraph orchestrator workflow and Deep Agents subagents.

## Workflow

- **`orchestrator_graph.py`** — `baseline_tests` → `deep_orchestrator` → END (`main.py` entry).
- **`baseline_blackboard_node.py`** — Baseline `TestRunSnapshot` on `Blackboard`, with the pytest failures parsed (`build_test_run_snapshot`); it never sets `last_test`, which means "a patch was tested".
- **`deep_orchestrator.py`** — `create_deep_agent` + subagents, budget checks, `MigrationOutcome`.
- **`orchestrator_tools.py`** — `read_blackboard_status` (includes `manifest_removed_rows`), `run_*` subagent delegates (each accepts `orchestrator_instructions`); `run_*` tools let `BudgetExceeded` from a subagent propagate so the run ends with the budget outcome instead of a tool error; `run_patch_reviewer` on approval calls deterministic apply + rescan + test via `apply_approved_batch_and_run_tests`, passing `OrchestratorToolContext.rescan`. `run_code_reviewer` runs `codeql_code_reviewer.invoke_codeql_code_reviewer`; its response carries `api_status`, `removed_members`, `surface_unavailable_packages`, `signature_changes`, `files` and `search_summary` next to `coverage` / `uncovered_packages`, and it accepts `orchestrator_instructions` like the other handoffs though the scan ignores them.
- **`codeql_code_reviewer.py`** — The code reviewer: CodeQL database of the target repo, one query per changed package (import roots via `utils/code_retrieval.import_name_for`, explicit `scan_prefixes` for Maven) plus, on an interpreter upgrade, one query over the stdlib modules the repo imports (package `python`), rows folded by `utils/code_retrieval.dedupe_and_cap` (round-robin caps, 100 per file / 1500 total). Stdlib rows are judged on the spot by the `InterpreterJudge` and only the `removed` ones kept (`kept` is working code; `unknown` stdlib rows are flow paths through call results such as `re.compile.findall`), so only stdlib breakage reaches the manifest. `coverage` is complete unless a query failed or no interpreter was available to judge the stdlib (then `python` is in `uncovered_packages`). Merges through `merge_manifest`, then annotates. `rescan_after_apply` runs the same scan on the patched tree and reports `remaining_removed` / `removed_members`.
- **`stdlib_scan.py`** — `StdlibScanPlanner` selects the stdlib modules to query: the first segment of every absolute import in the repo (`ast`, skipping virtualenvs and unparsable files) intersected with `sys.stdlib_module_names`, the modules removed from the stdlib in 3.x and the modules either interpreter surface knows. Nothing is scanned when no new interpreter is available.
- **`api_status.py`** — `ApiStatusAnnotator` marks every manifest row `removed` / `kept` / `unknown` by resolving its dotted `api_path` (or, for agent rows without one, the last identifier of `api_call`) in the package's public API at the old and new version. Surfaces come from `candidate_retrieval.services.runtime_surface.PyPIRuntimeSurface` (scratch venv, `uv pip install --exclude-newer <release date>`, `dir()` walk), recorded under `$CANDIDATE_RETRIEVAL_SNAPSHOT_DIR/api_surface`; Maven from `javap`. Rows of the pseudo-package `python` go to the `InterpreterJudge`: exact match in the stdlib surface of either interpreter (`PythonStdlibSurface`) first, then a resolution probe on the new and the old interpreter for the paths in neither surface (names served by a module `__getattr__` such as 3.8's `collections.Mapping`, members of instances such as `os.environ.get`). Agent rows without a CodeQL path are judged by their member when it is a dotted chain rooted in a stdlib module (`collections.Callable`); a bare name stays `unknown`, since the last-identifier fallback would match `typing.Callable` and call a removed alias `kept`. Python 3.6 and 3.7 cannot be installed by `uv`; they are judged through the oldest installable Python newer than them, which can only turn a `removed` into `unknown`, never invent one. `annotate_blackboard_manifest` runs after either reviewer; failures leave rows `unknown` and never stop the run. For `kept` rows with an `api_path`, `describe_parameter_change` compares the member's parameters (`[name, kind, has_default]`, recorded by the runtime surface) at both versions and sets `CodeOccurrence.signature_change`: a parameter renamed (same position and kind), removed (not reported when the new signature takes `**kwargs`), now keyword-only, or now required. Parameters are compared structurally, never as signature strings, whose default reprs differ between versions; on PyYAML 5.1 -> 6.0 exactly `yaml.load` and `yaml.load_all` are flagged (`Loader` is now required).
- **`manifest_prompt.py`** — `ManifestPromptRenderer` folds the manifest to one line per file and member for the fixer prompt: `<status>  <package>.<member>  <lines used>  <example use>`, `removed` first, `*` when `fixer_directives` or the failing test output (`last_test`, or the baseline before any patch was tested) name the member; a `signature:` continuation line under a member with a parameter change. Replaces the JSON dump in `fixer_graph.propose_patches_node`.
- **`orchestrator_delegate.py`** — Direct subagent invocation with blackboard-built task JSON plus orchestrator instructions in the HumanMessage brief.
- **`subagent_results.py`** — `format_subagent_task_message` for two-part subagent handoff prompts.
- **`pipeline_errors.py`** — `SubagentOutputError`, `SubagentPreconditionError`, and structured error response builders.
- **`blackboard_sync.py`** — Merge `task` `ToolMessage` JSON onto `Blackboard`.
- **`blackboard_utils.py`** — `merge_manifest`, `merge_research`, `merge_proposed`, `merge_patch_review`.
- **`web_research_cache.py`** — `configure_web_research_from_env` (called by `main.run_pipeline`): `WEB_SEARCH_CACHE_MODE` `live` (default) / `record` / `replay` routes search results, pages and changelogs through one `SnapshotStore` under `WEB_SEARCH_CACHE_DIR` (default `snapshots/`, snapshot id `web_search`). Replay serves only recorded lookups; a miss is a tool error, never a live call.
- **`utils.py`** — Deterministic apply/test helpers; `apply_approved_batch_and_run_tests` applies approved patches then runs tests, sets `fixer_directives` on apply or test failure; apply rolls back on patch failure; `run_budget_exhaustion_fallback` applies despite `revise` when fixer budget is exhausted; trivial manifest-scoped patch batches auto-approved via patch-reviewer fast path (≤6 patches, ≤20 changed lines per diff). Test snapshots classify pytest collection errors and return `summary`, `failure_kind`, `collection_errors`, `output_tail`, and `next_action`. `build_test_run_snapshot` parses the failures of every failing run from the whole output, not only the 150-line tail it keeps (a long short-summary list pushes the FAILURES section out of it): one per `____ test ____` section, error type and message from its first `E   ` line, `file_path` / `line_number` from its last `path.py:line:` line (the frame that raised); when truncation cut off the FAILURES header every section is read; collection errors as fallback. Test counts read every count of pytest's final line, in any order (`30 failed, 414 passed, 12 errors`); `summarize_test_snapshot` is the compact form subagent prompts get (5 distinct failures, each with the number of tests failing on it, 300-char messages, no tracebacks, 4000-char output tail).
- **`migrator_findings.py`** — Collect `compute_diff` outputs; recover inline edits from the migrator's final message when no tool calls were made; tolerate compact `prior_proposed` summaries (no `patches` key); merge partial edits per file; **`build_proposed_patch_batch`** assembles `ProposedPatchBatch` deterministically (no LLM formatter). Empty batches surface a diagnostic `reason` (via `classify_fixer_zero_patch_reason`) on the `invoke_fixer` response; the orchestrator decides the next action, no `next_action` is imposed.
- **`structured_output.py`** — Shared formatter coercion helper; structured subagents use inline repair in `orchestrator_delegate.py`.
- **`subagents/`** — SubAgent specs + `fixer` `CompiledSubAgent`. Patch reviewer uses built-in `response_format=PatchReview`, optional fast path, and `PATCH_REVIEWER_RECURSION_LIMIT` (default 16). `build_fixer_task` sends `last_test` and, until a patch was tested, the `baseline` as `summarize_test_snapshot` summaries. `web_search.WebSearchToolContext` holds one handoff's tool state; its bound methods `web_search`, `read_page` and `fetch_changelog` are the agent's tools, with hard budgets (see LLM limits): an exhausted budget, a repeated query (normalised case and whitespace) or consecutive search errors return `budget_exhausted` / `duplicate_query` / `search_unavailable` without a network call, and tell the agent to write its digest. `fetch_changelog` returns the window of the changelog that starts where the version range first appears; pages are cached per URL for the handoff.
- **`subgraphs/fixer_graph.py`** — `parse_task` → `propose_patches` (manifest rendered per member with `api_status`, see `manifest_prompt.py`) → `format_batch`; `parse_task` keeps `orchestrator_instructions` and `baseline` from the task JSON, and the migrator's user message leads with the instructions and ends with the baseline. The migrator streams the **full message state** (`utils.agent_utils.stream_agent_to_completion`) so the final short agent turn cannot drop earlier `compute_diff` `ToolMessage`s; the last complete snapshot is retained on recursion limit; `CODE_MIGRATOR_RECURSION_LIMIT` default 40. A pass without `compute_diff` output is retried when `fixer_directives` are set or the latest test run (`last_test`, else the baseline) failed; instructions alone never trigger a retry.
- **`orchestrator_delegate._invoke_agent_with_structured_repair`** — shared by web search and patch reviewer. When the agent hits its recursion limit without an answer, the dangling tool calls are closed and one repair turn (`recursion_limit` 6) asks it to call the schema's output tool with what it has, plus an agent-specific hint (web search: empty notes are acceptable; patch reviewer: a partial review must be `revise`, never `approve`). Only a second failure is a `SubagentOutputError`.

## Model provider

Every agent builds its model through `utils.agent_utils.make_chat_model`, configured by `utils/llm_config.load_llm_settings` from `pipeline.toml` `[llm]` with environment overrides (`LLM_PROVIDER` ollama / vllm / openrouter, `MODEL`, `OPENAI_API_BASE`, `OLLAMA_BASE_URL`). Two retry layers sit on the orchestrator invoke: `utils.agent_utils.invoke_with_provider_retry` re-invokes up to three times on transient provider rejections (OpenRouter's relayed 400 "Provider returned error", 502/504), and `_invoke_orchestrator_with_tool_call_repair` appends a repair turn when the provider rejects the model's tool-call JSON (`ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS`, default 2).

## LLM provider

Set `LLM_PROVIDER` (`ollama` | `vllm` | `openrouter`) and `MODEL` in `.env`, or defaults in `pipeline.toml` `[llm]`. See `.env.example` for profile snippets. All graph nodes use `make_chat_model()` from `utils/agent_utils.py`.

## LLM limits

Built-in controls (no custom invoke wrappers). Orchestrator and subagent generation is capped at `utils.agent_utils.DEFAULT_SUBAGENT_NUM_PREDICT` (32768), well above every legitimate turn (peak 24.8k): uncapped, the web-search agent, the patch reviewer and the orchestrator each looped for 131,072 tokens in one turn and returned an empty message (the `LLM END` log line now shows `finish`, `content_chars`, `tool_calls` and `invalid_tool_calls`). A tighter cap is wrong for reasoning models: DeepSeek V4.1 Flash counts reasoning tokens against the cap, and at 2048 the patch reviewer spent every token reasoning and never produced its `PatchReview` (two of the seven re-run failures).

| Control | Env var | Default |
|---------|---------|---------|
| Request timeout | `LLM_TIMEOUT` / `OLLAMA_LLM_TIMEOUT` | 180s |
| Non-streaming agents (Ollama) | `OLLAMA_DISABLE_STREAMING_FOR_AGENTS` | false |
| Orchestrator generation cap | `ORCHESTRATOR_NUM_PREDICT` | 32768 |
| Fixer generation cap | `FIXER_NUM_PREDICT` | 32768 |
| Reviewer generation cap | `PATCH_REVIEWER_NUM_PREDICT` | 32768 |
| Web-search generation cap | `WEB_SEARCH_NUM_PREDICT` | 32768 |
| Web-search ReAct steps | `WEB_SEARCH_RECURSION_LIMIT` | 16 |
| Web searches per handoff | `WEB_SEARCH_MAX_SEARCHES` | 6 |
| Page reads per handoff (`read_page`, `fetch_changelog`) | `WEB_SEARCH_MAX_PAGES` | 3 |
| Consecutive search errors before search is declared unavailable | `WEB_SEARCH_MAX_CONSECUTIVE_ERRORS` | 2 |
| Characters returned per page or changelog | `WEB_SEARCH_PAGE_MAX_CHARS` | 6000 |
| Fixer ReAct steps | `CODE_MIGRATOR_RECURSION_LIMIT` | 40 |
| Orchestrator resumes after an early stop | `ORCHESTRATOR_MAX_RESUMES` | 2 |
| Reviewer ReAct steps | `PATCH_REVIEWER_RECURSION_LIMIT` | 16 |
| Orchestrator tool-call repair retries | `ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS` | 2 |

Patch reviewer fast path skips the LLM when batches are small, manifest-scoped, and minimally changed. Otherwise `build_patch_reviewer_task` sends the spec, knowledge and proposed batch as JSON followed by the manifest in the fixer's compact form (`manifest_prompt.ManifestPromptRenderer`); the raw manifest rows made the reviewer's first prompt grow to 157k tokens on a 394-row manifest. On reviewer failure, `run_patch_reviewer` sets `revise` directives and blocks repeat calls on the same wave until `run_fixer()` produces a new batch.

**Orchestrator instructions:** pass `orchestrator_instructions` on every `run_*` handoff so the subagent receives the orchestrator's latest observations alongside the auto-built JSON payload. Structured subagents (`code-reviewer`, `web-search`, `patch-reviewer`) get one repair re-prompt when output fails schema validation. Loop control relies on `max_llm_calls` and `max_fixer_iterations` budgets only. The agent loop ends on any assistant message without a tool call, and free endpoints sometimes return an empty one; when that happens with work still pending on the blackboard (`deep_orchestrator.pending_work`: unreviewed batch, approved batch not applied, applied but untested, failing tests, no patch yet) and budget left, the run is resumed with its history plus a message naming the pending step, at most `ORCHESTRATOR_MAX_RESUMES` times. A patch reviewer `abort` is a verdict and is never resumed.


**Orchestrator tool-call recovery:** when the LLM provider rejects malformed tool-call JSON (or returns an empty Ollama stream), `deep_orchestrator` retries the invoke with a repair `HumanMessage` instead of aborting the pipeline. Configure extra retries via `ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS` (default `2`). Non-recoverable provider errors (e.g. insufficient memory) still fail fast.

## Observability

- **`main.py`** — opens `logs/run_*.log`, streams node updates, passes LangSmith-friendly tags/metadata on the top-level graph.
- **`utils/event_logger.py`** — file log sink; **`utils/pipeline_callbacks.py`** — LangChain callback handler for LLM/tool/handoff lines (wired in `deep_orchestrator` invoke config; forwarded into subagents).
- **`blackboard_sync.py`** — logs structured handoff results merged onto the blackboard.
- Optional **LangSmith** traces via env vars (`LANGCHAIN_TRACING_V2`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`).

```python
from models import Blackboard
from graph import orchestrator_workflow

board = Blackboard(spec=spec)
final = orchestrator_workflow.invoke({"blackboard": board.model_dump(mode="json")})
outcome = final.get("outcome")
```
