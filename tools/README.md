# Tools

Pipeline tools used by LangGraph subagents and deterministic nodes.

## Knowledge (`knowledge.py`)

| Tool | Purpose |
|------|---------|
| `web_search` | DuckDuckGo text search for migration notes |
| `fetch_changelog` | PyPI metadata + changelog URL/content |

### Timeouts

Blocking network calls are capped so agents do not hang indefinitely:

| Env var | Default | Applies to |
|---------|---------|------------|
| `TOOL_KNOWLEDGE_TIMEOUT_SECONDS` | 45 | `web_search` (DDGS runs in a thread with wall-clock limit) |
| `WEB_SEARCH_MAX_CONCURRENT` | 2 | `web_search`: searches in flight at once; one shared DDGS client per backend, built once (parallel client constructions froze the interpreter) |
| `TOOL_HTTP_TIMEOUT_SECONDS` | 15 | PyPI JSON and changelog HTTP GET |
| `TOOL_CHANGELOG_MAX_BYTES` | 524288 | Max changelog HTML downloaded before parsing |

On timeout, tools return `{"status": "error", "message": "..."}` via `@tool_guard` so the web-search agent can retry or continue.

## Write tools (`write_tools.py`)

`write_file` / `copy_file` refuse the source repository and any test file name (`utils.source_paths.is_test_path`). The orchestrator does not expose them (the fixer proposes diffs that `graph.utils` applies through `diff_tools.apply_diff`); test-file edits on that path are governed by `graph/test_edit_gate.py`.
