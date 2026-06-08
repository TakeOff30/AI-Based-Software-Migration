# Graph

LangGraph orchestrator workflow and Deep Agents subagents.

## Workflow

- **`orchestrator_graph.py`** — `baseline_tests` → `deep_orchestrator` → END (`main.py` entry).
- **`baseline_blackboard_node.py`** — Baseline `TestRunSnapshot` on `Blackboard`.
- **`deep_orchestrator.py`** — `create_deep_agent` + subagents, budget checks, `MigrationOutcome`.
- **`orchestrator_tools.py`** — `read_blackboard_status`, `run_*` subagent delegates (each accepts `orchestrator_instructions`); `run_patch_reviewer` on approval calls deterministic apply + test via `apply_approved_batch_and_run_tests`.
- **`orchestrator_delegate.py`** — Direct subagent invocation with blackboard-built task JSON plus orchestrator instructions in the HumanMessage brief.
- **`subagent_results.py`** — `format_subagent_task_message` for two-part subagent handoff prompts.
- **`pipeline_errors.py`** — `SubagentOutputError`, `SubagentPreconditionError`, and structured error response builders.
- **`blackboard_sync.py`** — Merge `task` `ToolMessage` JSON onto `Blackboard`.
- **`blackboard_utils.py`** — `merge_manifest`, `merge_research`, `merge_proposed`, `merge_patch_review`.
- **`utils.py`** — Deterministic apply/test helpers; `apply_approved_batch_and_run_tests` applies approved patches then runs tests, sets `fixer_directives` on apply or test failure; apply rolls back on patch failure; `run_budget_exhaustion_fallback` applies despite `revise` when fixer budget is exhausted; trivial manifest-scoped patch batches auto-approved via patch-reviewer fast path (≤6 patches, ≤20 changed lines per diff). Test snapshots classify pytest collection errors and return `summary`, `failure_kind`, `collection_errors`, `output_tail`, and `next_action`.
- **`migrator_findings.py`** — Collect `compute_diff` outputs; recover inline edits from the migrator's final message when no tool calls were made; tolerate compact `prior_proposed` summaries (no `patches` key); merge partial edits per file; **`build_proposed_patch_batch`** assembles `ProposedPatchBatch` deterministically (no LLM formatter). Empty batches surface a diagnostic `reason` (via `classify_fixer_zero_patch_reason`) on the `invoke_fixer` response; the orchestrator decides the next action, no `next_action` is imposed.
- **`structured_output.py`** — Shared formatter coercion helper; structured subagents use inline repair in `orchestrator_delegate.py`.
- **`subagents/`** — SubAgent specs + `fixer` `CompiledSubAgent`. Patch reviewer uses built-in `response_format=PatchReview`, optional fast path, and `PATCH_REVIEWER_RECURSION_LIMIT` (default 16).
- **`subgraphs/fixer_graph.py`** — `parse_task` → `propose_patches` → `format_batch`; migrator streams the **full message state** (`stream_mode="values"`) so the final short agent turn cannot drop earlier `compute_diff` `ToolMessage`s; the last complete snapshot is retained on recursion limit; `CODE_MIGRATOR_RECURSION_LIMIT` default 40.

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
| Fixer ReAct steps | `CODE_MIGRATOR_RECURSION_LIMIT` | 40 |
| Reviewer ReAct steps | `PATCH_REVIEWER_RECURSION_LIMIT` | 16 |
| Orchestrator tool-call repair retries | `ORCHESTRATOR_TOOL_CALL_REPAIR_ATTEMPTS` | 2 |

Patch reviewer fast path skips the LLM when batches are small, manifest-scoped, and minimally changed. On reviewer failure, `run_patch_reviewer` sets `revise` directives and blocks repeat calls on the same wave until `run_fixer()` produces a new batch.

**Orchestrator instructions:** pass thorough `orchestrator_instructions` on every `run_*` handoff (baseline failures, priorities, prior results). The seed message includes `baseline_failures` when baseline tests failed. Structured subagents (`code-reviewer`, `web-search`, `patch-reviewer`) get one repair re-prompt when output fails schema validation. Loop control relies on `max_llm_calls` and `max_fixer_iterations` budgets only.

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
