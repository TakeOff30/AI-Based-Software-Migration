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
| `WEB_SEARCH_BACKENDS` | `auto` | `web_search`: comma-separated engines, asked one at a time until one answers (e.g. `yandex,bing`); a single ddgs call with the list would query two at once and drop the slower one's answer when the other fails. `auto` is the library's choice: Wikipedia first, then engines at random. Engines that rate-limit the host answer "No results found" |
| `WEB_SEARCH_MIN_INTERVAL_S` | 0 | `web_search`: seconds between two engine requests from the process; engines block a host that sends a burst |
| `WEB_SEARCH_MAX_CONCURRENT` | 2 | `web_search`: searches in flight at once; one shared DDGS client per backend, built once (parallel client constructions froze the interpreter) |
| `TOOL_HTTP_TIMEOUT_SECONDS` | 15 | PyPI JSON and changelog HTTP GET |
| `TOOL_CHANGELOG_MAX_BYTES` | 524288 | Max changelog HTML downloaded before parsing |

On timeout, tools return `{"status": "error", "message": "..."}` via `@tool_guard` so the web-search agent can retry or continue.

## Fixer working copy (`staged_workspace.py`)

`StagedWorkspace` is created once per fixer round and gives the fixer its two tools,
`read_file` and `compute_diff`. Edits are kept in memory; disk is not touched.

```
compute_diff(file, old, new):
    content = staged[file] if file was edited this round else disk content
    check old occurs exactly once in content        # diff_tools.replace_once
    staged[file] = content with old replaced by new
read_file(file)  -> staged[file] or disk content
changed_files()  -> {file: staged content} for files that now differ from disk
```

So the fixer sees its own edits, a repeated edit returns `already_applied`, and edits that
overlap combine. When an `old_string` of more than `LARGE_EDIT_LINES` (60) lines does not match, the error also
tells the fixer to edit in pieces; a long `old_string` that matches is applied. `stage(file, content)` starts a round from given content: the fixer uses it for
the patches of a batch the reviewer sent back. `read_file` returns at most `MAX_READ_LINES` (400) lines per call, with a note
to read other parts by range, and answers a repeated read of an unchanged window with a short
note instead of the content again: whole reads of a 4,000-line module cost ~34k tokens each and
stay in the agent's context. The fixer subgraph builds one patch per file from `changed_files()`.
`diff_tools.compute_diff` keeps the stateless on-disk check; both share `replace_once`. An empty `new_string` deletes `old_string`. When a multi-line `old_string` starts like the file but stops matching, `replace_once` adds
`first_difference` (the line number, the file's line and the `old_string` line). Otherwise, when
`old_string` is not found, it adds `closest_line`: the
file line most like the first line of `old_string` (difflib ratio ≥ 0.6), so the agent can see
what differs (stray backslashes, indentation).

