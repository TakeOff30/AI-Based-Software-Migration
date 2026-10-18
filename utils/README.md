# Utils

## Event logger (`event_logger.py`)

Timestamped run logs under `logs/run_YYYYMMDD_HHMMSS_ffffff.log` (mirrored to stdout); the microseconds keep pipelines that start in the same second (parallel benchmark runs) in separate files, and the file is opened exclusively. Used by `main.run_pipeline` and graph nodes.

- `configure_log_file()` / `close_log_file()` — lifecycle
- `log_pipeline_section()` — `BEGIN` / `COMPLETE` markers for LangGraph phases
- `log_graph_node_update()` — LangGraph node state (compact `blackboard_summary` when present)
- `log_agent_invoke_*()` / `log_agent_final_response()` — invoke lifecycle + final assistant text
- `log_agent_actions()` — alias for `log_agent_final_response()` (no tool replay)
- `log_structured_output()` — Pydantic formatter results

## Pipeline callbacks (`pipeline_callbacks.py`)

`PipelineEventCallbackHandler` mirrors LangChain callback events into the run log:

- LLM start/end/error; `LLM END` also shows why the reply ended and what it carried (`finish=length content_chars=0 tool_calls=0 invalid_tool_calls=1`), from `finish_reason` (OpenAI-compatible) or `done_reason` (Ollama), and the names of the tools the reply called (`called=[read_file, compute_diff]`; a call to a tool the agent lacks is answered by the tool node without a `TOOL CALL` line)
- Tool call/response/error (including explicit `HANDOFF START` / `HANDOFF END` for delegate tools)
- Optional chain handoff lines

`build_pipeline_callbacks(budget_tracker=…, board=…)` returns the logging handler plus `LlmCallBudgetHandler` when a tracker is supplied and `TokenUsageHandler` when a blackboard is supplied. `emit_test_run(snapshot, raw_output)` sends the whole output of a test run on the migrated tree as the custom event `TEST_RUN_EVENT` to the callbacks of the current run (and does nothing outside a run); `graph.utils.apply_approved_batch_and_run_tests` calls it after each round, so an evaluation can keep the whole output while the agents get a short tail. Attach handlers on **invoke config** (`callbacks=…`) so Deep Agents forwards them into nested subagents.

## Code retrieval (`code_retrieval.py`)

`PrefixSelector` turns `scan_prefixes` into CodeQL query roots and matches each result row to its entry. A dotted Python entry (`OpenSSL.crypto`) queries the import root `OpenSSL` and keeps only rows whose API path lies under `OpenSSL.crypto`; Java prefixes pass through. The pipeline's code reviewer and the case-study harness (`evaluation/case_study/measure.py`) share it, so the agents are shown the same sites a run is scored against.

## Log redaction (`log_redaction.py`)

`redact(text)` blanks API keys, tokens and Bearer credentials. `redact_data(value)` applies it to every string in a JSON-like value; the case-study trace redacts each saved prompt and response that way **before** serializing it, because a pattern applied to the serialized text can consume the backslash of an escaped quote and leave invalid JSON.

## LLM settings (`llm_config.py`, `agent_utils.py`)

All agents are built with `AGENT_TEMPERATURE` (0.0) for reproducible runs. With `LLM_PROVIDER=openrouter`, `OPENROUTER_PROVIDER` (JSON) is passed as OpenRouter's `provider` routing object (`ChatOpenRouter.openrouter_provider`), e.g. `{"quantizations": ["fp8"]}` to pin quantization; unset, OpenRouter routes freely. A value that is not a JSON object raises `ValueError`, and `evaluation/timemachine_runner.run_benchmark` loads the settings before any task, so a bad setting stops the run instead of producing one error row per task.

## Token usage (`token_usage.py`)

`TokenUsageHandler` adds each chat-model response's `usage_metadata` (`input_tokens`, `output_tokens`) to `Blackboard.input_tokens` / `output_tokens`, across the orchestrator and every subagent. It counts the same way as the TimeMachine-Bench single-agent harness, so the totals are comparable. `MigrationOutcome` carries the totals to the benchmark row. The increments hold a lock: the orchestrator's parallel tool calls run subagents on LangGraph tool-node threads that share the blackboard.

## Budget tracker (`budget_tracker.py`)

Enforces hard caps on LLM invocations and fixer-agent iterations.

| Source | Keys |
|--------|------|
| [`pipeline.toml`](../pipeline.toml) `[budget]` | `max_llm_calls`, `max_fixer_iterations`, `llm_timeout_seconds` |
| [`pipeline.toml`](../pipeline.toml) `[llm]` | `provider`, `model`, optional `base_url` |
| Environment | `MAX_LLM_CALLS`, `MAX_FIXER_ITERATIONS` (override TOML budget); `FIXER_ROUND_MAX_CALLS`, `REVIEWER_ESTIMATE_CALLS`, `LLM_RESERVE_MARGIN_CALLS`, `NO_PROGRESS_ROUNDS` (environment only); `LLM_PROVIDER`, `MODEL`, keys (override TOML llm) |

- `load_llm_timeout_seconds()` — default httpx timeout from `[budget].llm_timeout_seconds` (used by `llm_config` / `agent_utils`; override with `LLM_TIMEOUT` or `OLLAMA_LLM_TIMEOUT`)

- `BudgetTracker(board)` — `record_llm_call()`, `begin_fixer_iteration()`; check-then-increment under one lock, so concurrent subagents never exceed a cap
- `reserve()`, `next_fixer_round_cap()`, `rounds_without_progress()`, `check_progress()`, `status()` — the round control the orchestrator's tools apply and show: the reserve is the dearest patch review so far (else `reviewer_estimate_calls`, 15) plus `reserve_margin_calls` (10); a round's cap is `fixer_round_max_calls` within what the reserve leaves, 0 below 5 calls; `check_progress()` raises `NoProgress` after `no_progress_rounds` (3; 0 never) test rounds that set no new best on any measure in `board.round_progress` (oracle passes, project passes, collection errors, outgoing uses left), the baseline counting as the start. Oracle passes alone stopped the dspy pilot too early: its oracle cannot load until every litellm import on `import dspy`'s path is gone
- `build_budget_abort_outcome()` / `outcome_from_budget_exc()` — failed run for eval; `test_summary` keeps the last `TEST_SUMMARY_MAX_CHARS` (8000) of the last test output, where the summary and the last failures are, and `running_subagent` names the subagent the stop interrupted
- `format_budget_log_block()` — append to `logs/run_*.log`
- `LlmCallBudgetHandler` — wired via `build_pipeline_callbacks(budget_tracker=…)` on orchestrator invoke config (not on `ChatOllama` directly). It sets `raise_error = True`: LangChain otherwise logs a callback's exception and lets the model call go ahead, so the cap would only be checked between orchestrator tool calls and a subagent round could run past it. The orchestrator tools re-raise `BudgetExceeded` from a subagent instead of turning it into a tool error.

When fixer iterations are exhausted with patch review still at `revise`, `graph/utils.run_budget_exhaustion_fallback` applies the latest batch and runs tests once before aborting.

## LLM config (`llm_config.py`)

- `load_llm_settings()` — `pipeline.toml` `[llm]` then env (`LLM_PROVIDER`, `MODEL`, `OPENAI_API_BASE`, `OPENROUTER_API_KEY` / `OPENAI_API_KEY`)
- Providers: `ollama` (`ToolNamingChatOllama`: ChatOllama that sends each tool result's `tool_name`, which langchain-ollama omits and Ollama's /api/chat does not recover from `tool_call_id`; gpt-oss's template otherwise renders every result as coming from `functions.`), `vllm` / `openrouter` (ChatOpenAI, OpenAI-compatible API), `gemini` (`ChatGoogleGenerativeAI`, key `GEMINI_API_KEY`; the native client sends Gemini 3's thought signatures back with earlier tool calls, which the OpenAI-compatible endpoint drops, and the next turn would be rejected; `num_predict` maps to `max_output_tokens`)

## Agent utils (`agent_utils.py`)

- `make_chat_model()` — builds ChatOllama or ChatOpenAI from `load_llm_settings()`; optional per-call token cap (`num_predict` / `max_tokens`)
- `make_chat_ollama()` — deprecated alias for `make_chat_model()`
- `stream_agent_to_completion()` — streams an agent with `stream_mode="values"` and returns an `AgentRun`: the last cumulative state and whether a `GraphRecursionError` cut it short, so the work done before the limit is kept
- `close_dangling_tool_calls()` — answers the tool calls of a trailing AI turn with a "Not executed" `ToolMessage`; OpenAI-compatible endpoints reject a conversation with an unanswered tool call
- `llm_timeout_seconds()` — effective timeout (`LLM_TIMEOUT`, `OLLAMA_LLM_TIMEOUT`, or `pipeline.toml`)
- Ollama-only: `OLLAMA_NUM_CTX`, `OLLAMA_DISABLE_STREAMING_FOR_AGENTS`
- `LLM_REASONING` (Ollama and OpenRouter): `true`/`false`/a level (`low`, `medium`, `high`); unset = provider default. A thinking model left unset still reasons, but the client drops the reasoning, so an agent loop loses it between calls. Set, it is kept in `additional_kwargs['reasoning_content']` and sent back. Ollama gets it as `ChatOllama.reasoning`; OpenRouter as the `reasoning` request parameter (`openrouter_reasoning`: `{"enabled": …}` or `{"effort": level}`)
- OpenRouter is built with `ChatOpenRouter` (`langchain-openrouter`), not `ChatOpenAI`: `ChatOpenAI` ignores OpenRouter's `reasoning` / `reasoning_details` fields. vLLM stays on `ChatOpenAI`. The timeout is passed in milliseconds, as the OpenRouter SDK expects
- Agent token caps — `ORCHESTRATOR_NUM_PREDICT`, `FIXER_NUM_PREDICT`, `PATCH_REVIEWER_NUM_PREDICT`, `WEB_SEARCH_NUM_PREDICT`, default `DEFAULT_SUBAGENT_NUM_PREDICT` (32768; `none`/`off` disables); reasoning counts against the cap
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

`ModelCallCap(limit, held_back=n)` ends an agent's loop before its model call number `limit - n` with a
"Stopped: this round's ... model calls are used up" message and sets `hit`; with `repairing` set the
last `n` calls are allowed too. The fixer graph gives each round one cap and uses the held-back calls
for the step-cap repair turn, which asks for edits. That turn's recursion limit is `fixer_graph.repair_recursion_limit`:
one model call passes the model node, the tools node and each middleware hook node (4 steps for the fixer), times
the 6 held-back calls, plus one. The fixed limit of 12 it replaces stopped the repair after 3 calls on every
dolphinscheduler pilot ("Recursion limit of 12 reached"). A round the cap ended returns `round_capped: true` to the
orchestrator with a note that the batch may be partial; before, it read only "Migrated 2 file(s)".

`OwnSystemPrompt(prompt)` replaces the system message of every model call with `prompt`: the
orchestrator's `create_deep_agent` adds a base prompt and sections for tools `OfferedTools` never offers.

`OfferedTools(names)` passes only the named tools to the model on every call
(`request.override(tools=...)`). The orchestrator uses it: `create_deep_agent` always adds its
own tools (filesystem, `execute`, `task`, `write_todos`) and cannot leave them out. The
orchestrator prompt forbids them, yet with them offered Gemini 2.5 Flash-Lite sent malformed tool
calls in 7 of 8 turns (0 of 8 with only the `run_*` tools and `read_blackboard_status`).

`code_retrieval.distribution_for(import_root)` is the inverse of `import_name_for` (`yaml` -> `pyyaml`).
`naive_import_name` is the name a reader guesses from the distribution (`any-llm-sdk` -> `any_llm_sdk`);
`IMPORT_NAME_OVERRIDES` maps `any-llm-sdk` to `any_llm` as a stopgap for the CodeQL scan and for runs
without a test environment. Where the environment is known, the pipeline reads the import roots from
the installed distribution instead (`tools/target_inspection.py`).

## Test and source paths (`source_paths.py`)

One rule set for "is this a test" in both ecosystems: `is_test_path` (a `test`/`tests`/`testing` parent directory, or the per-ecosystem file name rule), `is_production_source_file` and `is_test_source_file` (right suffix, outside excluded directories, test or not). Users: the test-edit gate (`graph/test_edit_gate.py`), the patch reviewer fast path, `write_tools`, the CodeQL row filter (`code_retrieval.occurrence_from_row`, which keeps test-source rows only with `include_tests=True`) and the case-study scorer.
