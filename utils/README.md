# Utils

## Event logger (`event_logger.py`)

Timestamped run logs under `logs/run_YYYYMMDD_HHMMSS.log` (mirrored to stdout). Used by `main.run_pipeline` and graph nodes.

- `configure_log_file()` / `close_log_file()` — lifecycle
- `log_graph_node_update()` — LangGraph node state JSON
- `log_agent_invoke_*()` / `log_agent_actions()` — agent summaries
- `log_structured_output()` — Pydantic formatter results

## Pipeline callbacks (`pipeline_callbacks.py`)

`PipelineEventCallbackHandler` mirrors LangChain callback events into the run log:

- LLM start/end/error
- Tool call/response/error (including `task` handoffs)
- Optional chain handoff lines

`build_pipeline_callbacks(budget_tracker=…)` returns the logging handler plus `LlmCallBudgetHandler` when a tracker is supplied. Attach handlers on **invoke config** (`callbacks=…`) so Deep Agents forwards them into nested subagents.

## Budget tracker (`budget_tracker.py`)

Enforces hard caps on LLM invocations and fixer-agent iterations.

| Source | Keys |
|--------|------|
| [`pipeline.toml`](../pipeline.toml) `[budget]` | `max_llm_calls`, `max_fixer_iterations` |
| Environment | `MAX_LLM_CALLS`, `MAX_FIXER_ITERATIONS` (override TOML) |

- `BudgetTracker(board)` — `record_llm_call()`, `begin_fixer_iteration()`
- `build_budget_abort_outcome()` / `outcome_from_budget_exc()` — failed run for eval
- `format_budget_log_block()` — append to `logs/run_*.log`
- `LlmCallBudgetHandler` — wired via `build_pipeline_callbacks(budget_tracker=…)` on orchestrator invoke config (not on `ChatOllama` directly)

Eval JSONL fields (`pipeline_llm_calls`, `pipeline_budget_exceeded`, etc.) are written by `evaluation/timemachine_runner.py`; metrics formulas are unchanged.

## Optional LangSmith tracing

Set `LANGCHAIN_TRACING_V2=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT` (see `.env.example`). Deep Agents tags subagent runs with `ls_agent_type=subagent` automatically.
