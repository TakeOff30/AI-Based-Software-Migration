# Changelog

## Unreleased

### Added

- **`candidate_retrieval/`** — MVP pipeline to discover alternative Python libraries: CodeQL usage extraction, LLM keyword/query generation (`coerce_structured_output`), deterministic Libraries.io search, Deep Agents orchestrator with `library_search` subagent (`web_search` tool), and CLI (`python -m candidate_retrieval.main`). On orchestrator failure or empty output, falls back to Libraries.io-only candidates. See `candidate_retrieval/README.md`.

### Changed

- **Retriever findings tuning:** truncation and fallback limits live in configurable `[retriever_findings]` (`pipeline.toml`, loaded by `utils/retrieval_findings.py`). `graph/code_retriever_node.py` delegates to `collect_retriever_findings`; **`utils/agent_utils.py`** (`parse_tool_content`, `tool_content_as_dict`) parses LangChain’s Python-`repr` tool payloads after JSON decode fails.

- **Graph / tools cleanup:** shared pipeline/agent helpers consolidated in **`utils/agent_utils.py`** (`tool_guard`, `make_chat_ollama`, message/tool parsing, `extract_last_valid_json`); shorter docstrings on `tools/filesystem.py` and `tools/execution.py` (corrected `run_tests` description); `grep_pattern` reports 1-based `line_number`; shared test factories in `tests/conftest.py`.
- **`FilePatch` no longer includes `new_content`.** Patches are applied only via `unified_diff` in `execute_migration_node`, which removes the failure mode where a placeholder string (e.g. literal `"null"`) overwrote entire files. Migration plan and migration executor prompts were updated; unit tests construct patches with `compute_diff` only.

### Removed

- **Google ADK pipeline:** removed the unused `agents/` package, ADK-only helpers (`utils/callbacks`, `utils/llm_factory`), `google-adk` / direct `litellm` dependencies, and the `root_agent` system prompt. Runtime is LangGraph + LangChain `ChatOllama` only (see README). Docker image no longer copies `agents/`. `.env.example` documents `MODEL` / `OLLAMA_BASE_URL` for graph nodes.

### Fixed

- **Unit tests:** `tests/conftest.py` sets a default `MODEL` so graph modules import during collection; `list_files` tests now match the shallow directory-listing API.
