# Tools

Pipeline tools used by LangGraph subagents and deterministic nodes.

## Knowledge (`knowledge.py`)

| Tool | Purpose |
|------|---------|
| `web_search` | Web text search for migration notes through the active `search_backend` (live: ddgs, engine `bing`) |
| `fetch_changelog` | PyPI metadata + changelog URL/content |
| `fetch_page_text` | Plain text of one web page, read through the lookup cache (used by the web-search agent's `read_page`) |

The web-search agent does not call these directly: `graph/subagents/web_search.WebSearchToolContext` wraps them with per-handoff budgets (see `graph/README.md`).

### Search backend (`search_backend.py`)

`LiveDDGSBackend` queries the ddgs metasearch library; `RecordedSearchBackend` puts a record/replay cache in front of any backend. `graph/web_research_cache.py` wires both from `WEB_SEARCH_CACHE_MODE`.

### Settings

| Env var | Default | Applies to |
|---------|---------|------------|
| `LOOKUP_TIMEOUT_SECONDS` | 45 | `web_search`: hard wall-clock deadline for one search |
| `WEB_SEARCH_MAX_CONCURRENT` | 2 | `web_search`: searches in flight at once; one shared DDGS client per backend, built once (parallel client constructions froze the interpreter) |
| `WEB_SEARCH_DDGS_BACKEND` | `bing` | ddgs engine; `duckduckgo` posts to html.duckduckgo.com, which is unreachable from the evaluation host |

PyPI metadata and page downloads use a 10 s httpx timeout. Tools return `{"status": "error", "message": "..."}` via `@tool_guard` instead of raising, so the agent can continue.

## Filesystem (`filesystem.py`)

`read_file` refuses binary files (a NUL byte in the first 8 KiB, git's test) with `reason: binary_file`, and returns at most `READ_FILE_MAX_CHARS` (100,000 characters, about 25k tokens) per call, cut at a whole line (a single longer line is cut at the limit); a capped read has `truncated: true` and a `message` naming the `start_line` to continue from. `grep_pattern` skips binary files. One read of a SQLite test database had put about 208k tokens into every later turn of the fixer.

## Repository scope (`repo_scope.py`)

`RepoScopedFileTools(root)` gives the agents their file tools: `read_file`, `grep_pattern` and `compute_diff`, each delegating to the unconfined function after resolving the path (relative paths against the repository root, symlinks followed) and answering `{"status": "error", "reason": "outside_repository"}` for anything outside it. `tools(*names)` builds the `StructuredTool`s with the unconfined tool's description plus the scope rule. The fixer (`fixer_migrator_tools`) and the patch reviewer (`patch_reviewer_tools`) get them for the target repository. Unconfined, the fixer read `/etc/passwd` and `/proc/self/environ` (the process environment, API keys included) while searching for a clone that had been deleted. Approved patches were already refused outside the target by `graph.utils` when applied.

## Execution (`execution.py`)

`run_tests` runs the test command as given, clears `.pytest_cache` first, condenses pytest's warnings summary to one line per distinct warning with its count (`condense_pytest_warnings`), then keeps the last `truncate_tail_lines` lines. Without the condensing, a suite with thousands of warnings left no failure section in the kept tail.

## Diffs (`diff_tools.py`)

`compute_diff` works on the LF text `read_file` returns and builds diffs with `unified_diff_text`, which adds the `\ No newline at end of file` marker `patch` needs. `apply_diff` applies them with `patch`: the backup and the restore after a failure are byte-exact, a file that uses CRLF gets CRLF hunk lines, and no `.rej`/`.orig` files are left behind.
