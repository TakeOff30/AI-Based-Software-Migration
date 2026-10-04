# Graph

LangGraph orchestrator workflow and Deep Agents subagents.

## Workflow

- **`orchestrator_graph.py`** — `baseline_tests` → `deep_orchestrator` → END (`main.py` entry).
- **`baseline_blackboard_node.py`** — Baseline `TestRunSnapshot` on `Blackboard`.
- **`deep_orchestrator.py`** — `create_deep_agent` + subagents, budget checks, `MigrationOutcome`.
- **`orchestrator_tools.py`** — `read_blackboard_status` (includes `manifest_removed_rows`), `run_*` subagent delegates (each accepts `orchestrator_instructions`); `run_patch_reviewer` on approval calls deterministic apply + rescan + test via `apply_approved_batch_and_run_tests`, passing `OrchestratorToolContext.rescan`. `run_code_reviewer` runs `codeql_code_reviewer.invoke_codeql_code_reviewer`; its response carries `api_status`, `removed_members`, `surface_unavailable_packages`, `files` and `search_summary` next to `coverage` / `uncovered_packages`, and it accepts `orchestrator_instructions` like the other handoffs though the scan ignores them.
- **`codeql_code_reviewer.py`** — Under `test_edit_policy = "harness_only"` rows in test source files are kept apart as `manifest.test_occurrences` (same dedupe/caps and API-status annotation, never counted in `occurrences`, the search summary or `remaining_removed`); the response adds `test_occurrences` and `rescan_after_apply` adds `remaining_removed_in_tests`. The code reviewer: CodeQL database of the target repo, one query per changed package (import roots via `utils/code_retrieval.import_name_for`, explicit `scan_prefixes` for Maven) plus, on an interpreter upgrade, one query over the stdlib modules the repo imports (package `python`), rows folded by `utils/code_retrieval.dedupe_and_cap` (round-robin caps, 100 per file / 1500 total). Stdlib rows are judged on the spot by the `InterpreterJudge` and only the `removed` ones kept (`kept` is working code; `unknown` stdlib rows are flow paths through call results such as `re.compile.findall`), so only stdlib breakage reaches the manifest. `coverage` is complete unless a query failed or no interpreter was available to judge the stdlib (then `python` is in `uncovered_packages`). Merges through `merge_manifest`, then annotates. `rescan_after_apply` runs the same scan on the patched tree and reports `remaining_removed` / `removed_members`.
- **`stdlib_scan.py`** — `StdlibScanPlanner` selects the stdlib modules to query: the first segment of every absolute import in the repo (`ast`, skipping virtualenvs and unparsable files) intersected with `sys.stdlib_module_names`, the modules removed from the stdlib in 3.x and the modules either interpreter surface knows. Nothing is scanned when no new interpreter is available.
- **`api_status.py`** — `ApiStatusAnnotator` marks every manifest row `removed` / `kept` / `unknown` by resolving its dotted `api_path` (or, for agent rows without one, the last identifier of `api_call`) in the package's public API at the old and new version. Surfaces come from `candidate_retrieval.services.runtime_surface.PyPIRuntimeSurface` (scratch venv, `uv pip install --exclude-newer <release date>`, `dir()` walk), recorded under `$CANDIDATE_RETRIEVAL_SNAPSHOT_DIR/api_surface`; Maven from `javap`. Rows of the pseudo-package `python` go to the `InterpreterJudge`: exact match in the stdlib surface of either interpreter (`PythonStdlibSurface`) first, then a resolution probe on the new and the old interpreter for the paths in neither surface (names served by a module `__getattr__` such as 3.8's `collections.Mapping`, members of instances such as `os.environ.get`). Agent rows without a CodeQL path are judged by their member when it is a dotted chain rooted in a stdlib module (`collections.Callable`); a bare name stays `unknown`, since the last-identifier fallback would match `typing.Callable` and call a removed alias `kept`. Python 3.6 and 3.7 cannot be installed by `uv`; they are judged through the oldest installable Python newer than them, which can only turn a `removed` into `unknown`, never invent one. `annotate_blackboard_manifest` runs after either reviewer; failures leave rows `unknown` and never stop the run.
- **`manifest_prompt.py`** — `ManifestPromptRenderer` folds the manifest to one line per file and member for the fixer prompt: `<status>  <package>.<member>  <lines used>  <example use>`, `removed` first, `*` when `fixer_directives` or the last test output name the member. Replaces the JSON dump in `fixer_graph.propose_patches_node`. `manifest.test_occurrences` (R_test) are rendered after the production files under a `# Test harness` heading that states what may and may not change in a test.
- **`test_edit_gate.py`** — `TestEditGate`, the only place a patch to a test file is allowed, refused or reverted. `graph.utils.apply_proposed_batch` sends every patch through `guard(path, diff, apply)`, so the budget fallback cannot bypass it. Production files pass straight through. Under `MigrationSpec.test_edit_policy = "forbid"` (default) a test patch is never applied (`PatchResult.status = "rejected"`, verdict `forbidden`). Under `"harness_only"` a test **source** file is applied, its oracle is compared with the same file in the untouched `source_repo_path`, and on any violation the file is written back to its pre-apply content (so earlier accepted harness edits survive) with verdict `rejected`; test data files (`tests/*.json`, ...) are refused, since they hold expected values. Every verdict becomes a `TestEditRecord` on `board.test_edit_log` and one `[test_edit_gate]` log line. The outgoing-library prefixes used to mask exception types come from `codeql_code_reviewer.scan_targets`.
- **`oracle/`** — The oracle check. `base.py`: `TestFileOracle` / `TestOracle` (test names, per test the assert fingerprints, parametrized cases, skip markers), `OracleChecker.compare(before, after)` shared by all languages, `OracleViolation` reason codes `test_removed`, `test_count_decreased`, `assert_removed`, `assert_changed`, `test_data_changed`, `skip_added`, `parse_error`. A fingerprint keeps an assert's operators, literals, assertion form (`assertEqual`, `raises`, ...), exception types and enclosing `try/except`, and folds every other subtree into a hole `·`, so `r.get_json()` -> `r.json()` passes while `{"a": 1}` -> `{"a": 2}` does not. Locals assigned a pure literal and read by an assert are part of its fingerprint. An exception type imported from the outgoing library is `⟨LIB⟩` and may become any non-builtin type; builtins and project types must stay. Old fingerprints must be a sub-multiset of the new ones (asserts may be added). `python_checker.py`: `PythonOracleChecker` on the stdlib `ast` (pytest functions, `Test*` / `TestCase` classes, `pytest.mark.skip/skipif/xfail`, `unittest.skip*`, `expectedFailure`, `pytest.skip/xfail/importorskip()`, `self.skipTest()`, `pytestmark`). `java_checker.py`: `JavaOracleChecker` on tree-sitter-java (in-process, no classpath; a syntax error is `parse_error`): methods annotated `@Test` / `@ParameterizedTest` / `@RepeatedTest` / `@TestFactory` / `@TestTemplate` and JUnit 3 `test*` methods in `TestCase` subclasses, named `Class.method`; AssertJ chains (`assertThat(x).isEqualTo("a")`) and bare matcher calls (`equalTo(200)`) keep their method names; `@Test(expected = X.class)`, `@CsvSource` / `@ValueSource` cases; skips `@Ignore`, `@Disabled*`, `@Enabled*`, `assume*()`; exception types resolve through single-type imports, unimported simple names count as `java.lang` / same package and must stay. `checker_for(ecosystem, library_prefixes)` picks the checker from a registry. Known limits: expected values built in helpers, fixtures, class attributes or other modules are not followed; the actual side of an assert is a hole by design; a change of assertion style (`assert ==` vs `assertEqual`) is rejected.
- **`orchestrator_delegate.py`** — Direct subagent invocation with blackboard-built task JSON plus orchestrator instructions in the HumanMessage brief.
- **`subagent_results.py`** — `format_subagent_task_message` for two-part subagent handoff prompts.
- **`pipeline_errors.py`** — `SubagentOutputError`, `SubagentPreconditionError`, and structured error response builders.
- **`blackboard_sync.py`** — Merge `task` `ToolMessage` JSON onto `Blackboard`.
- **`blackboard_utils.py`** — `merge_manifest`, `merge_research`, `merge_proposed`, `merge_patch_review`.
- **`utils.py`** — Deterministic apply/test helpers; `apply_approved_batch_and_run_tests` applies approved patches (each through `TestEditGate`) then runs tests, sets `fixer_directives` on apply or test failure; when the gate refused or reverted test files the response carries `apply.rejected`, `oracle_check {policy, accepted, rejected}` and `next_action: run_fixer`, and the rejection reasons lead `fixer_directives` (tests still run, on the reverted tree); apply rolls back on patch failure; `run_budget_exhaustion_fallback` applies despite `revise` when fixer budget is exhausted; trivial manifest-scoped patch batches auto-approved via patch-reviewer fast path (≤6 patches, ≤20 changed lines per diff). Test snapshots classify pytest collection errors and return `summary`, `failure_kind`, `collection_errors`, `output_tail`, and `next_action`.
- **`migrator_findings.py`** — Collect `compute_diff` outputs; recover inline edits from the migrator's final message when no tool calls were made; tolerate compact `prior_proposed` summaries (no `patches` key); merge partial edits per file; **`build_proposed_patch_batch`** assembles `ProposedPatchBatch` deterministically (no LLM formatter). Empty batches surface a diagnostic `reason` (via `classify_fixer_zero_patch_reason`) on the `invoke_fixer` response; the orchestrator decides the next action, no `next_action` is imposed.
- **`structured_output.py`** — Shared formatter coercion helper; structured subagents use inline repair in `orchestrator_delegate.py`.
- **`subagents/`** — SubAgent specs + `fixer` `CompiledSubAgent`. Patch reviewer uses built-in `response_format=PatchReview`, optional fast path, and `PATCH_REVIEWER_RECURSION_LIMIT` (default 16).
- **`subgraphs/fixer_graph.py`** — `parse_task` → `propose_patches` (manifest rendered per member with `api_status`, see `manifest_prompt.py`) → `format_batch`; migrator streams the **full message state** (`stream_mode="values"`) so the final short agent turn cannot drop earlier `compute_diff` `ToolMessage`s; the last complete snapshot is retained on recursion limit; `CODE_MIGRATOR_RECURSION_LIMIT` default 40.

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

**Orchestrator instructions:** pass `orchestrator_instructions` on every `run_*` handoff so the subagent receives the orchestrator's latest observations alongside the auto-built JSON payload. Structured subagents (`code-reviewer`, `web-search`, `patch-reviewer`) get one repair re-prompt when output fails schema validation. Loop control relies on `max_llm_calls` and `max_fixer_iterations` budgets only. The agent loop ends on any assistant message without a tool call, and free endpoints sometimes return an empty one; when that happens with work still pending on the blackboard (`deep_orchestrator.pending_work`: unreviewed batch, test edits refused or reverted by the test-edit gate, failing tests, removed members left, no patch yet) and budget left, the run is resumed with its history plus a message naming the pending step, at most `ORCHESTRATOR_MAX_RESUMES` times. A patch reviewer `abort` is a verdict and is never resumed.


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
