# Tools

The functions the agents call as tools, and the deterministic helpers the graph nodes use to read files,
apply diffs and run tests. Every agent tool is confined to the target repository (or to a read-only copy
of the installed target libraries), and a tool returns `{"status": "error", ...}` instead of raising
(`utils.agent_utils.tool_guard`), so the agent can read the error and go on.

## Knowledge (`knowledge.py`, `page_text.py`)

The web search agent needs the new API as it is really called, and a search snippet (about 150
characters) never shows that. For this reason the tools return whole page text in windows, and every
lookup goes through a cache that can be recorded and replayed (`graph/web_research_cache.py`).

- `web_search(query)`: titles, URLs and snippets. Status `success` (results may be empty),
  `unavailable` (no engine answered), `timeout`, `not_recorded` (missing from a replay snapshot) or `error`.
- `fetch_page_text(url)`: the main text of a page with its code blocks kept between ``` fences
  (`page_text.page_text`). A GitHub file page is read from `raw.githubusercontent.com` (`raw_source_url`),
  a non HTML body is returned as it is (`readable_text`), and a `<meta http-equiv="refresh">` is followed up
  to `MAX_REFRESH_HOPS` (2) times. Pages are fetched with `primp` and a browser fingerprint.
- `page_window(text, start_line)`: `PAGE_WINDOW_LINES` (150) lines from `start_line`, with the next
  start line.
- `fetch_changelog(package, from_version, to_version)`: PyPI metadata, the changelog URL and its text.
- `fetch_release_docs(package, version)`: README and `project_urls` of exactly that release, from the
  versioned PyPI JSON.
- `release_doc_urls(package, version, project_urls)`: the versioned PyPI page, then the documentation,
  home and repository links.

The web search agent does not call these directly: `graph/subagents/web_search.WebSearchToolContext`
wraps them with budgets per handoff.

## Search backend (`search_backend.py`)

`LiveDDGSBackend` asks the ddgs engines one at a time and keeps only hits that share a word with the
query (`on_topic`). Every engine is a `BlockAwareEngine`: HTTP 202, 403 or 429 and captcha pages raise
`EngineBlocked`, so a blocked host is not mistaken for an empty answer. `YahooEngine` parses both result
layouts Yahoo serves. `RecordedSearchBackend` puts the record and replay cache in front of any backend.

```
search(query):
    for engine in WEB_SEARCH_BACKENDS:
        skip it while it cools down from a block
        EngineBlocked     -> start its cooldown, next engine
        other error       -> next engine
        hits on topic     -> return them
        no hits           -> an engine answered, next engine
    an engine answered    -> []                  # a real empty answer, never retried
    none answered         -> wait WEB_SEARCH_RETRY_AFTER_S, ask once more, then SearchUnavailable
```

`NotRecorded` is raised by a replay snapshot for a lookup it does not have. `fetch_unless_none` caches a
lookup but never records a None answer, so an unreadable page can still be recorded later.

## Target libraries (`target_inspection.py`, `java_surface.py`, `installed_packages.py`)

For a substitution the agents must know the import names and API of the target library as installed in
the test environment, not as they remember it.

- `inspect_target_libraries(environment, versions, workdir)`: runs a script inside the environment
  (`DockerImage`, run with `--network none`, or `LocalInterpreter`; `environment_for(spec)` picks one) that
  reports each distribution's import roots, public names and signatures, and copies its files (no
  `.pyc`/`.so`, none over 2 MB) into `workdir`. Failures are returned in `error`, never raised.
- `MavenImage`: the same for a Maven target, with the version from `mvn dependency:tree`, the surface from
  `javap` (parsed by `java_surface.surface_from_javap`) and the sources jars of the target's groupId as the
  package view.
- `InstalledPackageView`: read-only tools over the copied files: `list_installed_package`,
  `read_installed_package_file` (at most 400 lines) and `grep_installed_packages` (`.py`, `.pyi`, `.java`).
  `register_installed_packages(repo_root, view_root)` offers them to the agents of that repository, and
  `installed_package_tools(repo_root)` returns them (or none).

## Repository scope (`repo_scope.py`)

`RepoScopedFileTools(root)` gives the agents `list_files`, `read_file`, `grep_pattern` and `compute_diff`.
Each resolves the path against the repository root and answers `outside_repository` for anything outside
it and `git_metadata` for anything inside `.git`. `tools(*names)` builds the `StructuredTool`s. A
successful `read_file` is returned as plain text (`filesystem.render_read`), so quotes and newlines reach
the model unescaped. The patch reviewer gets `read_file` and `grep_pattern`.

## Filesystem (`filesystem.py`)

`read_file` refuses binary files (a NUL byte in the first 8 KiB) and returns at most `READ_FILE_MAX_CHARS`
(100,000) characters per call, cut at a whole line, with the `start_line` to continue from.
`grep_pattern` skips binary files.

## Fixer working copy (`staged_workspace.py`)

`StagedWorkspace(root)` is created once per fixer round. Edits stay in memory and disk is not touched,
so the fixer sees its own edits and two edits of the same file combine.

```
compute_diff(file, old, new):
    content = staged[file] if edited this round, else disk content
    old must occur exactly once                       # diff_tools.replace_once
    refuse when a .py file parsed before and not after  # syntax_error
    staged[file] = content with old replaced by new
read_file(file)  -> at most MAX_READ_LINES (400) lines; a range already returned gets a short note
grep_files(re)   -> matching lines of the working copy (at most 100), not counted as reads
changed_files()  -> {file: staged content} for files that differ from disk
```

- Reads are limited to `FIXER_MAX_READS` per round; past it `read_file` answers `budget_exhausted`.
- `compute_diff` with an empty `old_string` on a path that does not exist creates the file.
- When `old_string` does not match, the error names the first differing line (`first_difference`) or the
  closest line of the file (`closest_line`); one of more than `LARGE_EDIT_LINES` (60) lines also asks for
  smaller edits.
- `stage(file, content)` starts a round from given content (a batch the reviewer sent back), and
  `mark_read` counts lines the task already shows as read.
- `added_undefined_names()` lists, per edited Python file, the names the edits use that nothing defines
  (pyflakes).

## Diffs (`diff_tools.py`)

`compute_diff` replaces `old_string` with `new_string` and returns the unified diff
(`unified_diff_text`, with the `\ No newline at end of file` marker `patch` needs). `apply_diff` applies
it with `patch`: backup and restore are byte exact, CRLF files keep CRLF, and no `.rej`/`.orig` files are
left.

## Execution (`execution.py`)

`run_tests` runs the test command in its own process group, clears `.pytest_cache` first, condenses
pytest's warnings summary to one line per distinct warning (`condense_pytest_warnings`), then keeps the
last `truncate_tail_lines` (150) lines. On a timeout `stop_process_group` sends SIGTERM to the whole group,
then SIGKILL after 10 s, so a `docker run` started by the test command is stopped too.

## Write tools (`write_tools.py`)

`write_file` and `copy_file` refuse the source repository, anything inside `.git` and any test file name
(`utils.source_paths.is_test_path`). The orchestrator does not offer them: patches go through
`graph.utils` and `diff_tools.apply_diff`.

## Settings

| Env var | Default | Effect |
|---------|---------|--------|
| `LOOKUP_TIMEOUT_SECONDS` | 45 | wall clock limit of one `web_search` or page lookup |
| `WEB_SEARCH_BACKENDS` | `auto` | comma separated engines, asked in order; `auto` is `yahoo,duckduckgo,brave,mojeek`; an engine ddgs does not offer is refused |
| `WEB_SEARCH_MIN_INTERVAL_S` | 0 | seconds between two engine requests |
| `WEB_SEARCH_RETRY_AFTER_S` | 0 | wait before one more pass when no engine answered (0: no second pass) |
| `WEB_SEARCH_BLOCK_COOLDOWN_S` | 300 | seconds an engine that blocked the host is skipped |
| `WEB_SEARCH_MAX_CONCURRENT` | 2 | searches in flight at once |
| `FIXER_MAX_READS` | 40 | `read_file` calls per fixer round |
