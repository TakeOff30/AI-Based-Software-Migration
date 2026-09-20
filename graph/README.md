# Graph

LangGraph orchestrator workflow and Deep Agents subagents.

## Workflow

- **`orchestrator_graph.py`** — `baseline_tests` → `deep_orchestrator` → END (`main.py` entry).
- **`baseline_blackboard_node.py`** — Baseline `TestRunSnapshot` on `Blackboard`.
- **`deep_orchestrator.py`** — `create_deep_agent` + subagents, budget checks, `MigrationOutcome`.
- **`orchestrator_tools.py`** — `read_blackboard_status` (includes `manifest_removed_rows`), `run_*` subagent delegates (each accepts `orchestrator_instructions`), `apply_approved_patches` (with the CodeQL reviewer a successful apply re-scans the patched tree through `OrchestratorToolContext.rescan`, replaces the manifest and returns `rescan.remaining_removed` / `rescan.removed_members`; remaining members are written to `fixer_directives`; the blackboard freezes the manifest at the first successful apply as `reviewed_manifest`, for both reviewer variants, and keeps the last rescan count as `remaining_removed`), `run_tests_after_apply`. `run_code_reviewer` has two implementations selected by `CODE_RETRIEVER` (`graph/retriever_choice.py`): `codeql` (default) runs `codeql_code_reviewer.invoke_codeql_code_reviewer`, `llm` the code-reviewer agent; the tool's description tells the orchestrator which one it has, and both responses carry `api_status`, `removed_members`, `surface_unavailable_packages`, `files` and `search_summary` next to `coverage` / `uncovered_packages`.
- **`codeql_code_reviewer.py`** — Deterministic reviewer: CodeQL database of the target repo, one query per changed package (import roots via `utils/code_retrieval.import_name_for`, explicit `scan_prefixes` for Maven) plus, on an interpreter upgrade, one query over the stdlib modules the repo imports (package `python`), rows folded by `utils/code_retrieval.dedupe_and_cap` (round-robin caps, 100 per file / 1500 total). Stdlib rows are judged on the spot by the `InterpreterJudge` and only the `removed` ones kept (`kept` is working code; `unknown` stdlib rows are flow paths through call results such as `re.compile.findall`), so only stdlib breakage reaches the manifest. `coverage` is complete unless a query failed or no interpreter was available to judge the stdlib (then `python` is in `uncovered_packages`). Merges through `merge_manifest`, then annotates. `rescan_after_apply` runs the same scan on the patched tree and reports `remaining_removed` / `removed_members`.
- **`stdlib_scan.py`** — `StdlibScanPlanner` selects the stdlib modules to query: the first segment of every absolute import in the repo (`ast`, skipping virtualenvs and unparsable files) intersected with `sys.stdlib_module_names`, the modules removed from the stdlib in 3.x and the modules either interpreter surface knows. Nothing is scanned when no new interpreter is available.
- **`api_status.py`** — `ApiStatusAnnotator` marks every manifest row `removed` / `kept` / `unknown` by resolving its dotted `api_path` (or, for agent rows without one, the last identifier of `api_call`) in the package's public API at the old and new version. Surfaces come from `candidate_retrieval.services.runtime_surface.PyPIRuntimeSurface` (scratch venv, `uv pip install --exclude-newer <release date>`, `dir()` walk), recorded under `$CANDIDATE_RETRIEVAL_SNAPSHOT_DIR/api_surface`; Maven from `javap`. Rows of the pseudo-package `python` go to the `InterpreterJudge`: exact match in the stdlib surface of either interpreter (`PythonStdlibSurface`) first, then a resolution probe on the new and the old interpreter for the paths in neither surface (names served by a module `__getattr__` such as 3.8's `collections.Mapping`, members of instances such as `os.environ.get`). Agent rows without a CodeQL path are judged by their member when it is a dotted chain rooted in a stdlib module (`collections.Callable`); a bare name stays `unknown`, since the last-identifier fallback would match `typing.Callable` and call a removed alias `kept`. Python 3.6 and 3.7 cannot be installed by `uv`; they are judged through the oldest installable Python newer than them, which can only turn a `removed` into `unknown`, never invent one. `annotate_blackboard_manifest` runs after either reviewer; failures leave rows `unknown` and never stop the run.
- **`manifest_prompt.py`** — `ManifestPromptRenderer` folds the manifest to one line per file and member for the fixer prompt: `<status>  <package>.<member>  <lines used>  <example use>`, `removed` first, `*` when `fixer_directives` or the last test output name the member. Replaces the JSON dump in `fixer_graph.propose_patches_node`.
- **`orchestrator_delegate.py`** — Direct subagent invocation with blackboard-built task JSON plus orchestrator instructions in the HumanMessage brief.
- **`subagent_results.py`** — `format_subagent_task_message` for two-part subagent handoff prompts.
- **`pipeline_errors.py`** — `SubagentOutputError`, `SubagentPreconditionError`, and structured error response builders.
- **`blackboard_sync.py`** — Merge `task` `ToolMessage` JSON onto `Blackboard`.
- **`blackboard_utils.py`** — `merge_manifest`, `merge_research`, `merge_proposed`, `merge_patch_review`.
- **`utils.py`** — Deterministic apply/test helpers; apply rolls back on patch failure; `run_budget_exhaustion_fallback` applies despite `revise` when fixer budget is exhausted; trivial manifest-scoped patch batches auto-approved via patch-reviewer fast path (≤6 patches, ≤20 changed lines per diff). Test snapshots classify pytest collection errors; `run_tests_after_apply` returns `summary`, `failure_kind`, `collection_errors`, `output_tail`, and `next_action`.
- **`migrator_findings.py`** — Collect `compute_diff` outputs; recover inline edits from the migrator's final message when no tool calls were made; tolerate compact `prior_proposed` summaries (no `patches` key); merge partial edits per file; **`build_proposed_patch_batch`** assembles `ProposedPatchBatch` deterministically (no LLM formatter). Empty batches surface a diagnostic `reason` (via `classify_fixer_zero_patch_reason`) on the `invoke_fixer` response; the orchestrator decides the next action, no `next_action` is imposed.
- **`structured_output.py`** — Shared formatter coercion helper; structured subagents use inline repair in `orchestrator_delegate.py`.
- **`subagents/`** — SubAgent specs + `fixer` `CompiledSubAgent`. Patch reviewer uses built-in `response_format=PatchReview`, optional fast path, and `PATCH_REVIEWER_RECURSION_LIMIT` (default 16).
- **`subgraphs/fixer_graph.py`** — `parse_task` → `propose_patches` (manifest rendered per member with `api_status`, see `manifest_prompt.py`) → `format_batch`; migrator streams the **full message state** (`stream_mode="values"`) so the final short agent turn cannot drop earlier `compute_diff` `ToolMessage`s; the last complete snapshot is retained on recursion limit; `CODE_MIGRATOR_RECURSION_LIMIT` default 40.

## Model provider

Every agent builds its model through `utils/chat_models.make_chat_model`: Ollama by default, any OpenAI-compatible endpoint (OpenRouter) when `OPENAI_API_BASE` is set (`LLM_PROVIDER` forces one). `utils.agent_utils.invoke_with_provider_retry` re-invokes the orchestrator, the structured subagents and the fixer migrator up to three times on transient provider rejections (OpenRouter's relayed 400 "Provider returned error", 502/504).

## LLM limits

Built-in controls (no custom invoke wrappers):

| Control | Env var | Default |
|---------|---------|---------|
| Request timeout | `OLLAMA_LLM_TIMEOUT` | 180s |
| Non-streaming agents | `OLLAMA_DISABLE_STREAMING_FOR_AGENTS` | false |
| Fixer generation cap | `FIXER_NUM_PREDICT` | 4096 |
| Reviewer generation cap | `PATCH_REVIEWER_NUM_PREDICT` | 2048 |
| Web-search generation cap | `WEB_SEARCH_NUM_PREDICT` | 4096 |
| Code-reviewer agent generation cap | `CODE_REVIEWER_NUM_PREDICT` | 8192 |
| Fixer ReAct steps | `CODE_MIGRATOR_RECURSION_LIMIT` | 40 |
| Orchestrator resumes after an early stop | `ORCHESTRATOR_MAX_RESUMES` | 2 |
| Reviewer ReAct steps | `PATCH_REVIEWER_RECURSION_LIMIT` | 16 |

Patch reviewer fast path skips the LLM when batches are small, manifest-scoped, and minimally changed. On reviewer failure, `run_patch_reviewer` sets `revise` directives and blocks repeat calls on the same wave until `run_fixer()` produces a new batch.

**Orchestrator instructions:** pass `orchestrator_instructions` on every `run_*` handoff so the subagent receives the orchestrator's latest observations alongside the auto-built JSON payload. Structured subagents (`code-reviewer`, `web-search`, `patch-reviewer`) get one repair re-prompt when output fails schema validation. Loop control relies on `max_llm_calls` and `max_fixer_iterations` budgets only. The agent loop ends on any assistant message without a tool call, and free endpoints sometimes return an empty one; when that happens with work still pending on the blackboard (`deep_orchestrator.pending_work`: unreviewed batch, approved batch not applied, applied but untested, failing tests, no patch yet) and budget left, the run is resumed with its history plus a message naming the pending step, at most `ORCHESTRATOR_MAX_RESUMES` times. A patch reviewer `abort` is a verdict and is never resumed.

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
