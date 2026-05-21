# Utils

## Budget tracker (`budget_tracker.py`)

Enforces hard caps on LLM invocations and fixer-agent iterations for the multi-agent refactor.

| Source | Keys |
|--------|------|
| [`pipeline.toml`](../pipeline.toml) `[budget]` | `max_llm_calls`, `max_fixer_iterations` |
| Environment | `MAX_LLM_CALLS`, `MAX_FIXER_ITERATIONS` (override TOML) |

- `BudgetTracker(board)` — `record_llm_call()`, `begin_fixer_iteration()`
- `build_budget_abort_outcome()` / `outcome_from_budget_exc()` — failed run for eval
- `format_budget_log_block()` — append to `logs/run_*.log`
- Pass `budget_tracker=` into `make_chat_ollama()` to count model calls via `LlmCallBudgetHandler`

Eval JSONL wiring is done in a later refactor step (`eval-outcome-adapter`).
