# Tools

Pipeline tools used by LangGraph subagents and deterministic nodes.

## Knowledge (`knowledge.py`)

| Tool | Purpose |
|------|---------|
| `web_search` | Text search (ddgs engines) for migration notes: titles, URLs, short snippets |
| `read_page` | Main text of a result page with its code blocks (`page_text.py`), `PAGE_WINDOW_LINES` (150) lines per call |
| `fetch_changelog` | PyPI metadata + changelog URL and the first 150 lines of the changelog |

A snippet is about 150 characters and never shows how an API is called, so the web-search agent
opens pages with `read_page`. Pages go through the lookup cache (`web_page` source) like the
changelog, so a replayed run reads the same text. Long pages come in windows: a whole GitHub
changelog page was 20k tokens in one turn. The note of a window names the next `start_line`.

`page_text.py` turns fetched HTML into that text:

```
drop menus, headers, footers, scripts
root = <main> | <article> | [role=main] | <body>
take every <pre> out, keep it verbatim, put it back between ``` fences
one line per block element, whitespace collapsed inside a line
```

A GitHub file page (`github.com/<owner>/<repo>/blob/<ref>/<path>`) is read from
`raw.githubusercontent.com` instead (`raw_source_url`): the blob page holds the file only in a
script payload. Pages are fetched through ddgs, which sends a browser fingerprint.

`LiveDDGSBackend` drops hits that share no word of three letters or more with the query
(`on_topic`): engines pad thin answers with unrelated pages. An engine whose hits are all off
topic counts as no answer, and the next engine is asked.

### Timeouts

Blocking network calls are capped so agents do not hang indefinitely:

| Env var | Default | Applies to |
|---------|---------|------------|
| `LOOKUP_TIMEOUT_SECONDS` | 45 | `web_search`, `read_page` (each lookup runs in a thread with a wall-clock limit) |
| `WEB_SEARCH_BACKENDS` | `auto` | `web_search`: comma-separated engines, asked one at a time until one answers (e.g. `yahoo,duckduckgo`); a name the installed ddgs does not offer is refused (ddgs itself would log a warning and search `auto`); a single ddgs call with the list would query two at once and drop the slower one's answer when the other fails. `auto` is the library's choice: Wikipedia first, then engines at random. Engines that rate-limit the host answer "No results found" |
| `WEB_SEARCH_MIN_INTERVAL_S` | 0 | `web_search`: seconds between two engine requests from the process; engines block a host that sends a burst |
| `WEB_SEARCH_RETRY_AFTER_S` | 0 | `web_search`: when every engine failed, wait this long and ask them all once more; 0 = no second pass. Engines refuse queries in bursts |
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

## Write tools (`write_tools.py`)

`write_file` / `copy_file` refuse the source repository and any test file name (`utils.source_paths.is_test_path`). The orchestrator does not expose them (the fixer proposes diffs that `graph.utils` applies through `diff_tools.apply_diff`); test-file edits on that path are governed by `graph/test_edit_gate.py`.
