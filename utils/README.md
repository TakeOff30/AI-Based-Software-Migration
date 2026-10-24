# Utils

Shared helpers of the pipeline: how the chat models are built, the agent middleware, the call budget,
logging, and the path and diff rules the graph and the tools both rely on.

## LLM settings and models (`llm_config.py`, `agent_utils.py`)

Every agent gets its model from `make_chat_model(temperature, num_predict)`, so a provider is configured
in one place. `load_llm_settings()` reads `pipeline.toml` `[llm]` (`provider`, `model`, `base_url`) and
then the environment.

- Providers: `ollama` (`ToolNamingChatOllama`, which sends the tool name with each tool result because
  Ollama's `/api/chat` does not recover it from the id), `vllm` (`ChatOpenAI`), `openrouter`
  (`ChatOpenRouter`, which keeps OpenRouter's reasoning fields that `ChatOpenAI` drops) and `gemini`
  (`ChatGoogleGenerativeAI`, which sends Gemini's thought signatures back with earlier tool calls).
- All agents run at `AGENT_TEMPERATURE` (0.0). Output is capped at `DEFAULT_SUBAGENT_NUM_PREDICT` (32768)
  unless the agent's own `*_NUM_PREDICT` setting says otherwise (see `graph/README.md`); reasoning tokens
  count against the cap.
- `stream_agent_to_completion()` streams an agent and returns an `AgentRun`: the last full state and
  whether the step limit cut it short, so the work done before the limit is kept.
- `close_dangling_tool_calls()` answers the open tool calls of a final AI turn with "Not executed",
  because OpenAI compatible endpoints reject a conversation with an unanswered call.
- `invoke_with_provider_retry()` retries a call up to three times on transient provider errors (502, 504,
  OpenRouter's relayed "Provider returned error").
- `tool_guard` wraps every tool function: an exception becomes an error dict, and numbers or booleans
  sent as strings are coerced.

## Agent middleware (`agent_middleware.py`)

- `TransientModelRetry(max_retries=2, initial_delay=5)`: retries a model call on a transport error,
  timeout, 429, 5xx or a reply with `finish_reason` `error`, doubling the wait up to 60 s. When the
  retries are spent it ends the loop with a message naming the error, or re-raises with
  `on_exhausted="raise"` (orchestrator and web search agent). Any other error, such as `BudgetExceeded`,
  is raised at once.
- `RepeatedFailingCallGuard(max_failures=3)`: a tool call (same name and arguments) that already failed
  three times is answered "Not run" with a hint; sent once more, it ends the loop. The fixer uses it.
- `RepeatedCallGuard(hint=...)`: the same for an agent whose tools only read (the web search agent):
  every result counts and the limit is one.
- `ModelCallCap(limit, held_back=n)`: ends the loop before model call `limit - n` and sets `hit`; with
  `repairing` set, the last `n` calls are allowed too. The fixer graph uses one per round.
- `OwnSystemPrompt(prompt)` and `OfferedTools(names)`: replace the system message and limit the offered
  tools on every call. The orchestrator uses them because `create_deep_agent` always adds its own prompt
  sections and tools.

## Budget (`budget_tracker.py`)

A run has a hard cap on LLM calls and fixer rounds, so a stuck model cannot spend without limit.

- `load_budget_limits()`: `pipeline.toml` `[budget]` (`max_llm_calls`, `max_fixer_iterations`), then the
  environment.
- `BudgetTracker(board)`: `record_llm_call()` and `begin_fixer_iteration()` check and increment under one
  lock, so parallel subagents never pass a cap.
- `reserve()` is the most expensive patch review so far (else `REVIEWER_ESTIMATE_CALLS`) plus
  `LLM_RESERVE_MARGIN_CALLS`. `next_fixer_round_cap()` is what is left after the reserve, at most
  `FIXER_ROUND_MAX_CALLS`, and 0 below 5 calls.
- `check_progress()` raises `NoProgress` after `NO_PROGRESS_ROUNDS` test rounds that set no new best on any
  measure (oracle passes, project passes, collection errors, outgoing uses left).
- `status()` is the budget view the orchestrator gets.
- `LlmCallBudgetHandler` counts each chat model start and raises when the cap is reached.
- `build_budget_abort_outcome()` / `outcome_from_budget_exc()` build the failed outcome; it keeps the last
  `TEST_SUMMARY_MAX_CHARS` (8000) characters of the test output and names the subagent that was running.

## Logging and tracing

- `event_logger.py`: the run log `logs/run_YYYYMMDD_HHMMSS_ffffff.log`, mirrored to stdout
  (`configure_log_file`, `close_log_file`, `log_pipeline_section`, `log_graph_node_update`,
  `log_agent_invoke_*`, `log_agent_final_response`, `log_structured_output`).
- `pipeline_callbacks.py`: `PipelineEventCallbackHandler` writes LLM, tool and handoff events to the run
  log; `LLM END` shows the finish reason and the tools called. `build_pipeline_callbacks(budget_tracker,
  board)` adds the budget and token handlers. `emit_test_run()` sends the whole output of a test round as
  the custom event `TEST_RUN_EVENT`. Attach the handlers on the invoke config (`callbacks=...`) so Deep
  Agents forwards them to the subagents.
- `token_usage.py`: `TokenUsageHandler` adds each response's `usage_metadata` to
  `Blackboard.input_tokens` / `output_tokens`, across all agents.
- `log_redaction.py`: `redact(text)` blanks API keys, tokens and Bearer credentials; `redact_data(value)`
  does it for every string in a JSON value.
- LangSmith tracing is optional: set `LANGCHAIN_TRACING_V2`, `LANGSMITH_API_KEY` and `LANGSMITH_PROJECT`
  (see `.env.example`).

## Code retrieval (`code_retrieval.py`, `maven_scan_copy.py`)

- `import_name_for(distribution)` maps a distribution to its import root (`IMPORT_NAME_OVERRIDES`, else
  `naive_import_name`); `distribution_for` is the inverse.
- `PrefixSelector` turns `scan_prefixes` into CodeQL query roots: a dotted Python entry (`OpenSSL.crypto`)
  queries `OpenSSL` and keeps only rows under `OpenSSL.crypto`.
- `occurrence_from_row` turns a CodeQL row into a `CodeOccurrence`; `dedupe_and_cap` folds rows with
  round robin caps from `pipeline.toml` `[code_retrieval]` (`max_occurrences_per_file` 100,
  `max_occurrences` 1500, `context_lines` 3).
- `maven_scan_copy.prepare_scan_copy` builds the copy of a Maven tree that CodeQL indexes: the removed
  libraries are declared again in the root pom so their calls still resolve. `ResolvingCodeQLAnalyzer`
  scans that copy and `restore_paths` maps rows back to the real tree.

## Paths and diffs

- `source_paths.py`: one rule for "is this a test" in both ecosystems: `is_test_path`,
  `is_production_source_file`, `is_test_source_file`, `is_protected`. Used by the test edit gate, the
  patch reviewer fast path, `write_tools` and the CodeQL row filter.
- `unified_diff.py`: `changed_source_lines(diff)` lists the lines a diff changes; `apply_unified_diff`
  applies one in memory and returns None when it does not match.
- `deadline.py`: `call_with_deadline(fn, seconds)` runs a blocking call on a thread and raises
  `DeadlineExceeded` when it does not return in time.

## Pipeline setup (`pipeline_setup.py`)

`build_migration_spec()` builds the `MigrationSpec` of a standalone run from `pipeline.toml`: it resets the
target repository from the source, computes the SBOM diff and creates the target venv.

## Settings

| Env var | Default | Effect |
|---------|---------|--------|
| `LLM_PROVIDER` | `pipeline.toml` `[llm].provider`, else `ollama` | `ollama`, `vllm`, `openrouter` or `gemini` |
| `MODEL` | `pipeline.toml` `[llm].model` | required |
| `OPENAI_API_BASE` / `OLLAMA_BASE_URL` | the provider's default URL | endpoint |
| `OPENROUTER_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY` | none | API key |
| `OPENROUTER_PROVIDER` | unset | JSON object passed as OpenRouter's `provider` routing, e.g. `{"quantizations": ["fp8"]}`; not an object raises `ValueError` |
| `LLM_REASONING` | provider default | `true`, `false` or a level (`low`, `medium`, `high`); when set, reasoning is kept and sent back |
| `LLM_TIMEOUT` / `OLLAMA_LLM_TIMEOUT` | `pipeline.toml`, else 180 s | request timeout |
| `OLLAMA_NUM_CTX` | 8192 | Ollama context window |
| `OLLAMA_DISABLE_STREAMING_FOR_AGENTS` | false | non streaming Ollama clients |
| `MAX_LLM_CALLS` | `[budget]`, else 100 | LLM calls per run |
| `MAX_FIXER_ITERATIONS` | `[budget]`, else 5 | fixer rounds per run |
| `FIXER_ROUND_MAX_CALLS` | unset | calls per fixer round (unset: whatever the reserve leaves) |
| `REVIEWER_ESTIMATE_CALLS` | 15 | reserve before any review was measured |
| `LLM_RESERVE_MARGIN_CALLS` | 10 | added to the reserve |
| `NO_PROGRESS_ROUNDS` | 3 | test rounds without progress before `NoProgress` (0: never) |
| `PYTHON_VERSION` | `[migration].python_version` | interpreter of a standalone run |
