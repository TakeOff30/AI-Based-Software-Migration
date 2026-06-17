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

`build_pipeline_callbacks(budget_tracker=…)` returns the logging handler plus `LlmCallBudgetHandler` when a tracker is supplied. Attach handlers on **invoke config** (`callbacks=…`) so Deep Agents forwards them into nested subagents.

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
- `LlmCallBudgetHandler` — wired via `build_pipeline_callbacks(budget_tracker=…)` on orchestrator invoke config (not on `ChatOllama` directly)

When the orchestrator exits with pending patches and failing tests, `run_deterministic_finish_hook` applies the latest batch and runs tests once via `apply_and_test_proposed_batch`.

## LLM config (`llm_config.py`)

- `load_llm_settings()` — `pipeline.toml` `[llm]` then env (`LLM_PROVIDER`, `MODEL`, `OPENAI_API_BASE`, `OPENROUTER_API_KEY` / `OPENAI_API_KEY`)
- Providers: `ollama` (ChatOllama), `vllm` / `openrouter` (ChatOpenAI, OpenAI-compatible API)

## Agent utils (`agent_utils.py`)

- `make_chat_ollama()` — default Ollama (`MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_NUM_CTX`); or OpenAI-compatible APIs when `LLM_PROVIDER=openrouter` (`OPENROUTER_API_KEY`, optional `OPENROUTER_API_BASE`) or `vllm`/`openai` (`OPENAI_API_BASE`, `OPENAI_API_KEY`). Shared: per-call `num_predict` / `max_tokens`, `OLLAMA_LLM_TIMEOUT`, optional `OLLAMA_DISABLE_STREAMING_FOR_AGENTS` (Ollama only)
- `structured_response_format(schema)` — returns `ToolStrategy` for OpenRouter/vLLM/OpenAI (avoids provider-native JSON binding failures); raw Pydantic schema for Ollama
- `ollama_llm_timeout_seconds()` — effective httpx timeout (`OLLAMA_LLM_TIMEOUT` env, else `pipeline.toml`)
- Patch reviewer token cap — `PATCH_REVIEWER_NUM_PREDICT` (default 2048; set `none`/`off` to disable)
- Fixer token cap — `FIXER_NUM_PREDICT` (default 4096; set `none`/`off` to disable)
- Orchestrator tool-call repair — `is_recoverable_llm_tool_call_error()`, `tool_call_repair_human_message()`; used by `graph/deep_orchestrator._invoke_orchestrator_with_tool_call_repair` when Ollama returns `error parsing tool call` or an empty stream

Eval JSONL fields (`pipeline_llm_calls`, `pipeline_budget_exceeded`, etc.) are written by `evaluation/timemachine_runner.py`; metrics formulas are unchanged.

## Optional LangSmith tracing

Set `LANGCHAIN_TRACING_V2=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT` (see `.env.example`). Deep Agents tags subagent runs with `ls_agent_type=subagent` automatically.
