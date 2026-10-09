# Utils

## Event logger (`event_logger.py`)

Timestamped run logs under `logs/run_YYYYMMDD_HHMMSS.log` (mirrored to stdout). Used by `main.run_pipeline` and graph nodes.

- `configure_log_file()` / `close_log_file()` — lifecycle
- `log_pipeline_section()` — `BEGIN` / `COMPLETE` markers for LangGraph phases
- `log_graph_node_update()` — LangGraph node state (compact `blackboard_summary` when present)
- `log_agent_invoke_*()` / `log_agent_final_response()` — invoke lifecycle + final assistant text
- `log_agent_actions()` — alias for `log_agent_final_response()` (no tool replay)
- `log_structured_output()` — Pydantic formatter results

## Pipeline callbacks (`pipeline_callbacks.py`)

`PipelineEventCallbackHandler` mirrors LangChain callback events into the run log:

- LLM start/end/error
- Tool call/response/error (including explicit `HANDOFF START` / `HANDOFF END` for delegate tools)
- Optional chain handoff lines

`build_pipeline_callbacks(budget_tracker=…)` returns the logging handler plus `LlmCallBudgetHandler` when a tracker is supplied. `emit_test_run(snapshot)` sends the output of a test run on the migrated tree as the custom event `TEST_RUN_EVENT` to the callbacks of the current run (and does nothing outside a run); `graph.utils.apply_approved_batch_and_run_tests` calls it after each round, so an evaluation can keep the whole output while the agents get a short tail. Attach handlers on **invoke config** (`callbacks=…`) so Deep Agents forwards them into nested subagents.

## Code retrieval (`code_retrieval.py`)

`PrefixSelector` turns `scan_prefixes` into CodeQL query roots and matches each result row to its entry. A dotted Python entry (`OpenSSL.crypto`) queries the import root `OpenSSL` and keeps only rows whose API path lies under `OpenSSL.crypto`; Java prefixes pass through. The pipeline's code reviewer and the case-study harness (`evaluation/case_study/measure.py`) share it, so the agents are shown the same sites a run is scored against.

## Log redaction (`log_redaction.py`)

`redact(text)` blanks API keys, tokens and Bearer credentials. `redact_data(value)` applies it to every string in a JSON-like value; the case-study trace redacts each saved prompt and response that way **before** serializing it, because a pattern applied to the serialized text can consume the backslash of an escaped quote and leave invalid JSON.

## Budget tracker (`budget_tracker.py`)

Enforces hard caps on LLM invocations and fixer-agent iterations.

| Source | Keys |
|--------|------|
| [`pipeline.toml`](../pipeline.toml) `[budget]` | `max_llm_calls`, `max_fixer_iterations`, `llm_timeout_seconds` |
| [`pipeline.toml`](../pipeline.toml) `[llm]` | `provider`, `model`, optional `base_url` |
| Environment | `MAX_LLM_CALLS`, `MAX_FIXER_ITERATIONS` (override TOML budget); `LLM_PROVIDER`, `MODEL`, keys (override TOML llm) |

- `load_llm_timeout_seconds()` — default httpx timeout from `[budget].llm_timeout_seconds` (used by `llm_config` / `agent_utils`; override with `LLM_TIMEOUT` or `OLLAMA_LLM_TIMEOUT`)

- `BudgetTracker(board)` — `record_llm_call()`, `begin_fixer_iteration()`
- `build_budget_abort_outcome()` / `outcome_from_budget_exc()` — failed run for eval
- `format_budget_log_block()` — append to `logs/run_*.log`
- `LlmCallBudgetHandler` — wired via `build_pipeline_callbacks(budget_tracker=…)` on orchestrator invoke config (not on `ChatOllama` directly). It sets `raise_error = True`: LangChain otherwise logs a callback's exception and lets the model call go ahead, so the cap would only be checked between orchestrator tool calls and a subagent round could run past it. The orchestrator tools re-raise `BudgetExceeded` from a subagent instead of turning it into a tool error.

When fixer iterations are exhausted with patch review still at `revise`, `graph/utils.run_budget_exhaustion_fallback` applies the latest batch and runs tests once before aborting.

## LLM config (`llm_config.py`)

- `load_llm_settings()` — `pipeline.toml` `[llm]` then env (`LLM_PROVIDER`, `MODEL`, `OPENAI_API_BASE`, `OPENROUTER_API_KEY` / `OPENAI_API_KEY`)
- Providers: `ollama` (ChatOllama), `vllm` / `openrouter` (ChatOpenAI, OpenAI-compatible API)

## Agent utils (`agent_utils.py`)

- `make_chat_model()` — builds ChatOllama or ChatOpenAI from `load_llm_settings()`; optional per-call token cap (`num_predict` / `max_tokens`)
- `make_chat_ollama()` — deprecated alias for `make_chat_model()`
- `llm_timeout_seconds()` — effective timeout (`LLM_TIMEOUT`, `OLLAMA_LLM_TIMEOUT`, or `pipeline.toml`)
- Ollama-only: `OLLAMA_NUM_CTX`, `OLLAMA_DISABLE_STREAMING_FOR_AGENTS`
- `LLM_REASONING` (Ollama and OpenRouter): `true`/`false`/a level (`low`, `medium`, `high`); unset = provider default. A thinking model left unset still reasons, but the client drops the reasoning, so an agent loop loses it between calls. Set, it is kept in `additional_kwargs['reasoning_content']` and sent back. Ollama gets it as `ChatOllama.reasoning`; OpenRouter as the `reasoning` request parameter (`openrouter_reasoning`: `{"enabled": …}` or `{"effort": level}`)
- OpenRouter is built with `ChatOpenRouter` (`langchain-openrouter`), not `ChatOpenAI`: `ChatOpenAI` ignores OpenRouter's `reasoning` / `reasoning_details` fields. vLLM stays on `ChatOpenAI`. The timeout is passed in milliseconds, as the OpenRouter SDK expects
- Patch reviewer token cap — `PATCH_REVIEWER_NUM_PREDICT` (default 2048; set `none`/`off` to disable)
- Fixer token cap — `FIXER_NUM_PREDICT` (default 4096; set `none`/`off` to disable)
- Orchestrator tool-call repair — `is_recoverable_llm_tool_call_error()`, `tool_call_repair_human_message()`; used by `graph/deep_orchestrator._invoke_orchestrator_with_tool_call_repair` when Ollama returns `error parsing tool call` or an empty stream

Eval JSONL fields (`pipeline_llm_calls`, `pipeline_budget_exceeded`, etc.) are written by `evaluation/timemachine_runner.py`; metrics formulas are unchanged.

## Optional LangSmith tracing

Set `LANGCHAIN_TRACING_V2=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT` (see `.env.example`). Deep Agents tags subagent runs with `ls_agent_type=subagent` automatically.

## Agent middleware (`agent_middleware.py`)

`RepeatedFailingCallGuard(max_failures=3)` is a LangChain `AgentMiddleware` for `create_agent`.
After each model call it looks at the requested tool calls:

```
for call in last_ai_message.tool_calls:
    if the same (name, args) already failed max_failures times:   # ToolMessage status error
        if it was blocked before: answer "Not run", add "Stopped: ...", jump to end of the loop
        else: answer "Not run ... change it or move on to the next file" and let the agent go on
```

The fixer uses it: with the recursion limit lifted, a model resending one failing call
(73 times in one tweepy run) would otherwise run until the pipeline's call budget. What the
agent did before the stop is kept. Blocking before stopping keeps the round going: on certbot, stopping at the first
repeat left seven of eight files untouched.

`RepeatedCallGuard(hint=...)` is the variant for an agent whose tools only read (the web-search
agent): every result counts, not only failures, and the limit is one. A read answers the same the
second time, so an exact repeat is answered "Not run: this exact call was already made; its
result is above" plus the hint, and the next repeat ends the loop. Subclasses change two hooks:
`_counts(tool_message)` (which results count) and `_blocked_text()`.

## Unified diffs (`unified_diff.py`)

`changed_source_lines(diff)` lists the source lines a single-file diff changes. `apply_unified_diff(source, diff)`
applies one in memory and returns None when a context or removed line does not match; the fixer
uses it to stage the patches of a batch the reviewer sent back.

`TransientModelRetry(max_retries=2, initial_delay=5)` wraps every model call of the four agents:

```
try the call; on a retryable error (is_retryable_model_error: transport error, timeout,
    429, 5xx, OpenRouter relay errors) wait and try again, doubling the wait
a reply with finish_reason 'error' counts as a failed call (OpenRouter answers some failed
    Gemini calls that way instead of raising)
still failing after max_retries -> reply with an AI message naming the error (the loop ends)
    (on_exhausted="raise" re-raises instead; the orchestrator uses it so a provider
     that stays down fails the run)
any other error, e.g. BudgetExceeded -> raise
```

LangChain's `ModelRetryMiddleware` is not used: with `on_failure="continue"` it also turns
errors it does not retry into a reply, which would swallow the budget stop.

`OfferedTools(names)` passes only the named tools to the model on every call
(`request.override(tools=...)`). The orchestrator uses it: `create_deep_agent` always adds its
own tools (filesystem, `execute`, `task`, `write_todos`) and cannot leave them out. The
orchestrator prompt forbids them, yet with them offered Gemini 2.5 Flash-Lite sent malformed tool
calls in 7 of 8 turns (0 of 8 with only the `run_*` tools and `read_blackboard_status`).

`code_retrieval.distribution_for(import_root)` is the inverse of `import_name_for` (`yaml` -> `pyyaml`).

## Test and source paths (`source_paths.py`)

One rule set for "is this a test" in both ecosystems: `is_test_path` (a `test`/`tests`/`testing` parent directory, or the per-ecosystem file name rule), `is_production_source_file` and `is_test_source_file` (right suffix, outside excluded directories, test or not). Users: the test-edit gate (`graph/test_edit_gate.py`), the patch reviewer fast path, `write_tools`, the CodeQL row filter (`code_retrieval.occurrence_from_row`, which keeps test-source rows only with `include_tests=True`) and the case-study scorer.
