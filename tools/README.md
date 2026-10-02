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

`RepoScopedFileTools(root)` gives the agents their file tools: `read_file`, `grep_pattern` and `compute_diff`, each delegating to the unconfined function after resolving the path (relative paths against the repository root, symlinks followed) and answering `{"status": "error", "reason": "outside_repository"}` for anything outside it. `tools(*names)` builds the `StructuredTool`s with the unconfined tool's description plus the scope rule. The patch reviewer (`patch_reviewer_tools`) gets `read_file` and `grep_pattern` for the target repository; `list_files` is scoped the same way.

`FixerWorkingCopy` (a `RepoScopedFileTools`) is the fixer's toolset for one pass (`fixer_migrator_tools`: `list_files`, `read_file`, `compute_diff`). Its `compute_diff` applies each edit to an in-memory copy of the file (`diff_tools.replace_once`), so later edits build on earlier ones and an edit of text an earlier edit replaced fails at once with a hint to match the edited version; `read_file` shows the edited text (`filesystem.read_text_lines`). Nothing is written to disk: the reviewed batch is applied later, and `migrator_findings.build_proposed_patch_batch` replays the same edits in the same order. Reads are limited to `FIXER_MAX_READS` (default 40) per pass; past it `read_file` answers `budget_exhausted` and tells the fixer to propose edits. Before, each edit was checked against the untouched file: overlapping edits all reported `success`, then the builder dropped the wave as `edits_unmatched_on_disk` (Gemini 3.8 Flash lost waves on 2 tasks this way); and Flash's fixer read 80-92 times on five tasks without an edit, 46 of 87 reads on one of them guessing paths that did not exist. Unconfined, the fixer read `/etc/passwd` and `/proc/self/environ` (the process environment, API keys included) while searching for a clone that had been deleted. Approved patches were already refused outside the target by `graph.utils` when applied.

## Execution (`execution.py`)

`run_tests` runs the test command as given, clears `.pytest_cache` first, condenses pytest's warnings summary to one line per distinct warning with its count (`condense_pytest_warnings`), then keeps the last `truncate_tail_lines` lines. Without the condensing, a suite with thousands of warnings left no failure section in the kept tail.

## Diffs (`diff_tools.py`)

`compute_diff` replaces `old_string` with `new_string` (an empty `new_string` deletes it; `old_string` is required). It works on the LF text `read_file` returns and builds diffs with `unified_diff_text`, which adds the `\ No newline at end of file` marker `patch` needs. `apply_diff` applies them with `patch`: the backup and the restore after a failure are byte-exact, a file that uses CRLF gets CRLF hunk lines, and no `.rej`/`.orig` files are left behind.
