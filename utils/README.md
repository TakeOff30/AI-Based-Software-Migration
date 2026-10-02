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

`build_pipeline_callbacks(budget_tracker=…, board=…)` returns the logging handler plus `LlmCallBudgetHandler` when a tracker is supplied and `TokenUsageHandler` when a blackboard is supplied. Attach handlers on **invoke config** (`callbacks=…`) so Deep Agents forwards them into nested subagents.

## LLM settings (`llm_config.py`, `agent_utils.py`)

All agents are built with `AGENT_TEMPERATURE` (0.0) for reproducible runs. With `LLM_PROVIDER=openrouter`, `OPENROUTER_PROVIDER` (JSON) is passed as OpenRouter's `provider` routing object (`extra_body`), e.g. `{"quantizations": ["fp8"]}` to pin quantization; unset, OpenRouter routes freely. A value that is not a JSON object raises `ValueError`, and `evaluation/timemachine_runner.run_benchmark` loads the settings before any task, so a bad setting stops the run instead of producing one error row per task.

## Token usage (`token_usage.py`)

`TokenUsageHandler` adds each chat-model response's `usage_metadata` (`input_tokens`, `output_tokens`) to `Blackboard.input_tokens` / `output_tokens`, across the orchestrator and every subagent. It counts the same way as the TimeMachine-Bench single-agent harness, so the totals are comparable. `MigrationOutcome` carries the totals to the benchmark row. The increments hold a lock: the orchestrator's parallel tool calls run subagents on LangGraph tool-node threads that share the blackboard.

## Budget tracker (`budget_tracker.py`)

Enforces hard caps on LLM invocations and fixer-agent iterations.

| Source | Keys |
|--------|------|
| [`pipeline.toml`](../pipeline.toml) `[budget]` | `max_llm_calls`, `max_fixer_iterations`, `llm_timeout_seconds` |
| [`pipeline.toml`](../pipeline.toml) `[llm]` | `provider`, `model`, optional `base_url` |
| Environment | `MAX_LLM_CALLS`, `MAX_FIXER_ITERATIONS` (override TOML budget); `LLM_PROVIDER`, `MODEL`, keys (override TOML llm) |

- `load_llm_timeout_seconds()` — default httpx timeout from `[budget].llm_timeout_seconds` (used by `llm_config` / `agent_utils`; override with `LLM_TIMEOUT` or `OLLAMA_LLM_TIMEOUT`)

- `BudgetTracker(board)` — `record_llm_call()`, `begin_fixer_iteration()`; check-then-increment under one lock, so concurrent subagents never exceed a cap
- `build_budget_abort_outcome()` / `outcome_from_budget_exc()` — failed run for eval; `test_summary` keeps `TEST_SUMMARY_MAX_CHARS` (8000) of the last test output, enough for the failing traceback
- `format_budget_log_block()` — append to `logs/run_*.log`
- `LlmCallBudgetHandler` — wired via `build_pipeline_callbacks(budget_tracker=…)` on orchestrator invoke config (not on `ChatOllama` directly); `raise_error = True`, so the model call that would exceed the cap raises `BudgetExceeded` instead of LangChain logging and swallowing it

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
- Agent token caps — `ORCHESTRATOR_NUM_PREDICT`, `FIXER_NUM_PREDICT`, `PATCH_REVIEWER_NUM_PREDICT`, `WEB_SEARCH_NUM_PREDICT`, default `DEFAULT_SUBAGENT_NUM_PREDICT` (32768; `none`/`off` disables); reasoning counts against the cap
- Orchestrator tool-call repair — `is_recoverable_llm_tool_call_error()`, `tool_call_repair_human_message()`; used by `graph/deep_orchestrator._invoke_orchestrator_with_tool_call_repair` when Ollama returns `error parsing tool call` or an empty stream

Eval JSONL fields (`pipeline_llm_calls`, `pipeline_budget_exceeded`, etc.) are written by `evaluation/timemachine_runner.py`; metrics formulas are unchanged.

## Optional LangSmith tracing

Set `LANGCHAIN_TRACING_V2=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT` (see `.env.example`). Deep Agents tags subagent runs with `ls_agent_type=subagent` automatically.
