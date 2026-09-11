# Changelog

## Unreleased

### Added

- **`candidate_retrieval/`** — MVP pipeline to discover alternative Python libraries: CodeQL usage extraction, LLM keyword/query generation, Libraries.io search, Deep Agents orchestrator that delegates `library_search` subagents via the `task` tool and merges results, and CLI. On orchestrator failure, falls back to Libraries.io plus any web findings collected during delegation.

### Changed

- **Code retrieval is deterministic.** `graph/code_retriever_node.py` no longer runs a ReAct agent over grep/AST tools; it builds one CodeQL database for the target repo, queries it once per package in the SBOM diff, and maps the rows straight to an `OccurrenceManifest`. Every `CodeOccurrence` field is derivable from a CodeQL row plus the file on disk, so the retrieval worker and its structured-output formatter were both removable — occurrences can no longer be invented, results are reproducible across runs, and aliased imports, subclassing and decorators are now visible where grep could not see them. Row → occurrence mapping, PyPI-name → import-name resolution (`beautifulsoup4` → `bs4`), test/venv filtering and the manifest caps live in **`utils/code_retrieval.py`**, tuned via optional `[code_retrieval]` in `pipeline.toml` (`context_lines`, `max_occurrences_per_file`, `max_occurrences`). The caps matter: the whole manifest is serialized into the migrator prompt. Missing `codeql` CLI or a failed database build raise; a single package's failed query is logged and reported in `search_summary`. Artifacts go to a temp dir removed after each run, or to `CODEQL_OUTPUT_DIR` when set. The root Docker image now ships the CodeQL CLI and `candidate_retrieval/`. The CodeQL CLI is pinned to 2.27.0 in both Dockerfiles: the previous 2.23.7 pin can no longer `codeql pack download codeql/python-all`, because the registry serves a manifest that release cannot parse.
- **`candidate_retrieval/codeql_analysis.py`:** `CODEQL_TEMPLATE` selects named columns (`filePath`, `startLine`, `endLine`, `memberName`) instead of an unparsed location object, and is `@kind table` accordingly. Existing consumers read `memberName` and are unaffected.

- **`utils/agent_utils.py`** (`parse_tool_content`, `tool_content_as_dict`) parses LangChain’s Python-`repr` tool payloads after JSON decode fails.

- **Graph / tools cleanup:** shared pipeline/agent helpers consolidated in **`utils/agent_utils.py`** (`tool_guard`, `make_chat_ollama`, message/tool parsing, `extract_last_valid_json`); shorter docstrings on `tools/filesystem.py` and `tools/execution.py` (corrected `run_tests` description); `grep_pattern` reports 1-based `line_number`; shared test factories in `tests/conftest.py`.
- **`FilePatch` no longer includes `new_content`.** Patches are applied only via `unified_diff` in `execute_migration_node`, which removes the failure mode where a placeholder string (e.g. literal `"null"`) overwrote entire files. Migration plan and migration executor prompts were updated; unit tests construct patches with `compute_diff` only.

### Removed

- **LLM code-retrieval path:** `manifest_formatter_node`, the `code_retriever` and `manifest_formatter` system prompts, `utils/retrieval_findings.py` (and its tests), `PipelineState.retriever_findings`, and the now-orphaned `utils/agent_utils.message_text`. The `format_manifest` graph node is gone; `retrieve_code` feeds `migrate_code` directly. `tools/filesystem.py`'s `list_files` / `get_imports` / `grep_pattern` / `parse_ast_calls` keep their tests but no longer have a graph consumer.
- **Google ADK pipeline:** removed the unused `agents/` package, ADK-only helpers (`utils/callbacks`, `utils/llm_factory`), `google-adk` / direct `litellm` dependencies, and the `root_agent` system prompt. Runtime is LangGraph + LangChain `ChatOllama` only (see README). Docker image no longer copies `agents/`. `.env.example` documents `MODEL` / `OLLAMA_BASE_URL` for graph nodes.

### Fixed

- **Unit tests:** `tests/conftest.py` sets a default `MODEL` so graph modules import during collection; `list_files` tests now match the shallow directory-listing API.
