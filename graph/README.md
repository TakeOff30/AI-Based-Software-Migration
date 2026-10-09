# Graph

LangGraph orchestrator workflow and Deep Agents subagents.

## Workflow

- **`orchestrator_graph.py`** — `baseline_tests` → `deep_orchestrator` → END (`main.py` entry).
- **`baseline_blackboard_node.py`** — Baseline `TestRunSnapshot` on `Blackboard`.
- **`deep_orchestrator.py`** — `create_deep_agent` + subagents, budget checks, `MigrationOutcome`. Handlers under `configurable.study_callbacks` in the graph config (what `main.run_pipeline(callbacks=…)` sets) join the pipeline's own callback list, which the orchestrator forwards to every subagent; the case-study tracer uses this. For a substitution, the orchestrator's first message starts with "Replace <source_libraries> with <target_libraries>." and carries a `migration_task` block (the two bundles, and the added, removed and upgraded packages from the SBOM diff); a version upgrade gets the same message as before. When the orchestrator hits its recursion limit, the outcome's `abort_reason` starts with "Orchestrator recursion limit reached", so an evaluation can tell that stop from the orchestrator giving up. The limit getters (`orchestrator_recursion_limit`, `max_resumes`, `orchestrator_tool_call_repair_attempts`, `subgraphs/fixer_graph.migrator_recursion_limit`) are public so a study can record them. `ORCHESTRATOR_TEMPERATURE` names the orchestrator's sampling temperature (as `FIXER_TEMPERATURE` in `subgraphs/fixer_graph.py` and `WEB_SEARCH_TEMPERATURE` / `PATCH_REVIEWER_TEMPERATURE` in `orchestrator_delegate.py`) so a study can record it.
- **`orchestrator_tools.py`** — `read_blackboard_status` (includes `manifest_removed_rows`), `run_*` subagent delegates (each accepts `orchestrator_instructions`); `run_patch_reviewer` on approval calls deterministic apply + rescan + test via `apply_approved_batch_and_run_tests`, passing `OrchestratorToolContext.rescan`. `run_code_reviewer` runs `codeql_code_reviewer.invoke_codeql_code_reviewer`; its response carries `api_status`, `removed_members`, `surface_unavailable_packages`, `files` and `search_summary` next to `coverage` / `uncovered_packages`, and it accepts `orchestrator_instructions` like the other handoffs though the scan ignores them.
- **`codeql_code_reviewer.py`** — The code reviewer: CodeQL database of the target repo, one query per changed package (import roots via `utils/code_retrieval.import_name_for`, explicit `scan_prefixes`: Maven package prefixes, or dotted Python entries such as `OpenSSL.crypto`, which `utils/code_retrieval.PrefixSelector` queries through their import root and narrows to that API subtree) plus, on an interpreter upgrade, one query over the stdlib modules the repo imports (package `python`), rows folded by `utils/code_retrieval.dedupe_and_cap` (round-robin caps, 100 per file / 1500 total). Stdlib rows are judged on the spot by the `InterpreterJudge` and only the `removed` ones kept (`kept` is working code; `unknown` stdlib rows are flow paths through call results such as `re.compile.findall`), so only stdlib breakage reaches the manifest. `coverage` is complete unless a query failed or no interpreter was available to judge the stdlib (then `python` is in `uncovered_packages`). Rows outside `spec.scan_paths` (the migration's scope, when set) are dropped before they become occurrences. Merges through `merge_manifest`, then annotates. `rescan_after_apply` runs the same scan on the patched tree and reports `remaining_removed` / `removed_members`.
- **`stdlib_scan.py`** — `StdlibScanPlanner` selects the stdlib modules to query: the first segment of every absolute import in the repo (`ast`, skipping virtualenvs and unparsable files) intersected with `sys.stdlib_module_names`, the modules removed from the stdlib in 3.x and the modules either interpreter surface knows. Nothing is scanned when no new interpreter is available.
- **`api_status.py`** — `ApiStatusAnnotator` marks every manifest row `removed` / `kept` / `unknown` by resolving its dotted `api_path` (or, for agent rows without one, the last identifier of `api_call`) in the package's public API at the old and new version. Surfaces come from `candidate_retrieval.services.runtime_surface.PyPIRuntimeSurface` (scratch venv, `uv pip install --exclude-newer <release date>`, `dir()` walk), recorded under `$CANDIDATE_RETRIEVAL_SNAPSHOT_DIR/api_surface`; Maven from `javap`. Rows of the pseudo-package `python` go to the `InterpreterJudge`: exact match in the stdlib surface of either interpreter (`PythonStdlibSurface`) first, then a resolution probe on the new and the old interpreter for the paths in neither surface (names served by a module `__getattr__` such as 3.8's `collections.Mapping`, members of instances such as `os.environ.get`). Agent rows without a CodeQL path are judged by their member when it is a dotted chain rooted in a stdlib module (`collections.Callable`); a bare name stays `unknown`, since the last-identifier fallback would match `typing.Callable` and call a removed alias `kept`. Python 3.6 and 3.7 cannot be installed by `uv`; they are judged through the oldest installable Python newer than them, which can only turn a `removed` into `unknown`, never invent one. `annotate_blackboard_manifest` runs after either reviewer; failures leave rows `unknown` and never stop the run.
- **`manifest_prompt.py`** — `ManifestPromptRenderer` folds the manifest to one line per file and member for the fixer prompt: `<status>  <package>.<member>  <lines used>  <example use>`, `removed` first, `*` when `fixer_directives` or the last test output name the member. Replaces the JSON dump in `fixer_graph.propose_patches_node`.
- **`api_status.py`** (status rule for whole packages) — every use of a package that leaves the environment (removed in the SBOM diff) or that a substitution replaces (`spec.source_libraries`) is `removed`, whatever its API surface says: all of it must go. Before, such rows stayed `unknown` and the fixer saw nothing it had to patch.
- **`orchestrator_delegate.py`** — Direct subagent invocation with blackboard-built task JSON plus orchestrator instructions in the HumanMessage brief.
- **`subagent_results.py`** — `format_subagent_task_message` for two-part subagent handoff prompts.
- **`pipeline_errors.py`** — `SubagentOutputError`, `SubagentPreconditionError`, and structured error response builders.
- **`blackboard_sync.py`** — Merge `task` `ToolMessage` JSON onto `Blackboard`.
- **`blackboard_utils.py`** — `merge_manifest`, `merge_research`, `merge_proposed`, `merge_patch_review`.
- **`utils.py`** — Deterministic apply/test helpers; `apply_approved_batch_and_run_tests` applies approved patches then runs tests, sets `fixer_directives` on apply or test failure; apply rolls back on patch failure; `run_budget_exhaustion_fallback` applies despite `revise` when fixer budget is exhausted; trivial manifest-scoped patch batches auto-approved via patch-reviewer fast path (≤6 patches, ≤20 changed lines per diff). Test snapshots classify pytest collection errors and return `summary`, `failure_kind`, `collection_errors`, `output_tail`, and `next_action`.
- **`migrator_findings.py`** — Collect `compute_diff` outputs; recover inline edits from the migrator's final message when no tool calls were made; tolerate compact `prior_proposed` summaries (no `patches` key); **`build_proposed_patch_batch`** assembles `ProposedPatchBatch` deterministically (no LLM formatter): one patch per file of the fixer's staged copy (`findings["staged_files"]`, see `tools/staged_workspace.py`), diffed against disk. Empty batches surface a diagnostic `reason` (via `classify_fixer_zero_patch_reason`) on the `invoke_fixer` response; the orchestrator decides the next action, no `next_action` is imposed.
- **`structured_output.py`** — Shared formatter coercion helper; structured subagents use inline repair in `orchestrator_delegate.py`.
- **`subagents/`** — SubAgent specs + `fixer` `CompiledSubAgent`. Patch reviewer uses built-in `response_format=PatchReview`, optional fast path, and `PATCH_REVIEWER_RECURSION_LIMIT` (default 16).
- **`subgraphs/fixer_graph.py`** — the migrator's `read_file` / `compute_diff` work on a `StagedWorkspace` created per `propose_patches` call, so it sees its own edits; edits recovered from its final message are staged the same way (`stage_recovered_inline_edits`). a batch the reviewer sent back (`revise`, never applied) is passed as `carry_over` by `subagents/fixer.build_fixer_task` and staged before the next round (`stage_carry_over`), so the fixer corrects its edits instead of redoing them; `RepeatedFailingCallGuard` (`utils/agent_middleware.py`) ends the loop when the migrator resends a call that already failed 3 times; an empty final reply (a reasoning model cut off at its output limit) does not end the round: the conversation continues without it, with a short nudge, up to `FIXER_EMPTY_REPLY_RETRIES` times (default 2). `parse_task` → `propose_patches` (manifest rendered per member with `api_status`, see `manifest_prompt.py`) → `format_batch`; migrator streams the **full message state** (`stream_mode="values"`) so the final short agent turn cannot drop earlier `compute_diff` `ToolMessage`s; the last complete snapshot is retained on recursion limit; `CODE_MIGRATOR_RECURSION_LIMIT` default 40.

## Model provider

Every agent builds its model through `utils.agent_utils.make_chat_model`, configured by `utils/llm_config.load_llm_settings` from `pipeline.toml` `[llm]` with environment overrides (`LLM_PROVIDER` ollama / vllm / openrouter, `MODEL`, `OPENAI_API_BASE`, `OLLAMA_BASE_URL`). Two retry layers sit on the orchestrator invoke: `utils.agent_utils.invoke_with_provider_retry` re-invokes up to three times on transient provider rejections (OpenRouter's relayed 400 "Provider returned error", 502/504), and `_invoke_orchestrator_with_tool_call_repair` appends a repair turn when the provider rejects the model's tool-call JSON (`ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS`, default 2).

## LLM provider

Set `LLM_PROVIDER` (`ollama` | `vllm` | `openrouter`) and `MODEL` in `.env`, or defaults in `pipeline.toml` `[llm]`. See `.env.example` for profile snippets. All graph nodes use `make_chat_model()` from `utils/agent_utils.py`.

## LLM limits

Built-in controls (no custom invoke wrappers):

| Control | Env var | Default |
|---------|---------|---------|
| Request timeout | `LLM_TIMEOUT` / `OLLAMA_LLM_TIMEOUT` | 180s |
| Non-streaming agents (Ollama) | `OLLAMA_DISABLE_STREAMING_FOR_AGENTS` | false |
| Fixer generation cap | `FIXER_NUM_PREDICT` | 4096 |
| Reviewer generation cap | `PATCH_REVIEWER_NUM_PREDICT` | 2048 |
| Web-search generation cap | `WEB_SEARCH_NUM_PREDICT` | 4096 |
| Fixer ReAct steps | `CODE_MIGRATOR_RECURSION_LIMIT` | 40 |
| Orchestrator resumes after an early stop | `ORCHESTRATOR_MAX_RESUMES` | 2 |
| Reviewer ReAct steps | `PATCH_REVIEWER_RECURSION_LIMIT` | 16 |
| Orchestrator tool-call repair retries | `ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS` | 2 |

Patch reviewer fast path skips the LLM when batches are small, manifest-scoped, and minimally changed. On reviewer failure, `run_patch_reviewer` sets `revise` directives and blocks repeat calls on the same wave until `run_fixer()` produces a new batch.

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

**Structured answers.** The web-search agent (`ResearchDigest`) and the patch reviewer (`PatchReview`) are built with `response_format=ToolStrategy(...)`: the final answer is one more tool call, so the agent can search or read first on every provider. Left to LangChain, a model whose profile allows native structured output (OpenRouter's Nemotron) is asked for JSON on every call, and the web-search agent answered with empty notes without searching; Ollama models got the tool strategy.

**Web-search agent.** Tools: `web_search` and `read_page`, plus `fetch_changelog` for version
migrations only (a substitution has no version range; offered it, Gemini filled one turn with 757
changelog calls on invented versions). It runs with `TransientModelRetry(on_exhausted="raise")` and
`RepeatedCallGuard`, which never runs an exact call twice since all its tools only read. For a
substitution it answers in `research_digest_for(target libraries + promoted + added)`, so a note
on a library the developer did not choose (Gemini kept advising `authlib`) is sent back. Raising matters: when
every retry of a Gemini turn came back with `finish_reason` "error", the old quiet ending was
followed by the JSON repair turn, and the model wrote a digest from memory without one search;
now `run_web_search` returns an error to the orchestrator and nothing reaches the blackboard. The
guard stops the agent that re-read the same five pages on every turn and alternated two failing
queries for 30 turns; after the stop the repair turn asks for the answer tool. `run_web_search` returns
the digest's `summary` next to the note count, so the orchestrator sees what was found. Each
`ApiMigrationNote` can carry an `example`: a few lines calling the new API, copied from a page the
agent read.

**Partial apply after `revise`.** `run_patch_reviewer` calls `utils.apply_approved_part_and_run_tests` on a `revise` review: the patches of files the reviewer approved are applied, the tree is re-scanned and the tests run; the sent-back patches stay `board.proposed` and are carried into the next fixer round (`subagents/fixer._unapplied_patches` now decides per file from `last_apply`). The fixer directives keep the reviewer's instructions next to the test failures. Without it a large substitution never applied anything: every partial batch had some file the reviewer rightly sent back.

**Orchestrator tools.** The orchestrator's model is offered only its own tools (`run_*`, `read_blackboard_status`) through `utils.agent_middleware.OfferedTools`; the tools `create_deep_agent` adds on its own (filesystem, `execute`, `task`, `write_todos`) are never offered.
