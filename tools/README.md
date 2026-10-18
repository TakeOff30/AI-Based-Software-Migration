# Tools

Pipeline tools used by LangGraph subagents and deterministic nodes.

## Knowledge (`knowledge.py`)

| Tool | Purpose |
|------|---------|
| `web_search` | Text search (ddgs engines, see `WEB_SEARCH_BACKENDS`) for migration notes: titles, URLs, short snippets. Status `success` (results may be empty), `unavailable` (no engine answered: blocked or unreachable), `timeout`, `not_recorded` (replay snapshot lacks the query) or `error` |
| `fetch_page_text` | Main text of one web page with its code blocks (`page_text.py`), read through the lookup cache; an unreachable page is not recorded |
| `page_window` | `PAGE_WINDOW_LINES` (150) lines of a page from `start_line`, with a note naming the next one |
| `fetch_changelog` | PyPI metadata + changelog URL and its whole text |
| `fetch_release_docs` | README (`info.description`) and `project_urls` of one release from `https://pypi.org/pypi/<name>/<version>/json`, through the lookup cache (`pypi_release` source, key `name@version`) |
| `release_doc_urls` | The versioned PyPI page, then the release's documentation, home and repository links (issue trackers and chat links dropped) |

A snippet is about 150 characters and never shows how an API is called, so the web-search agent
opens pages with `read_page`, which serves `fetch_page_text` in `page_window`s. Pages go through
the lookup cache (`web_page` source, keyed by the canonical URL) like the changelog, so a
replayed run reads the same text. Long pages come in windows: a whole GitHub changelog page was
20k tokens in one turn.

`page_text.py` turns fetched HTML into that text:

```
drop menus, headers, footers, scripts
root = <main> | <article> | [role=main] | <body>
take every <pre> out, keep it verbatim, put it back between ``` fences
one line per block element, whitespace collapsed inside a line
```

A GitHub file page (`github.com/<owner>/<repo>/blob/<ref>/<path>`) is read from
`raw.githubusercontent.com` instead (`raw_source_url`): the blob page holds the file only in a
script payload. Pages are fetched with `primp` and a browser fingerprint (documentation hosts behind
bot protection accept it). `readable_text` runs the HTML cleanup only on HTML: a raw README, JSON or
reStructuredText body comes back as it was (the cleanup had joined its lines). A
`<meta http-equiv="refresh">` page is followed up to `MAX_REFRESH_HOPS` (2) times
(`meta_refresh_target`); documentation roots redirect that way and hold no text themselves.

The unversioned PyPI JSON describes the newest release: for any-llm-sdk it showed 1.37.0 while the
project pinned 1.12.1. `fetch_release_docs` therefore always names the version. `fetch_changelog`
still reads the unversioned JSON: a changelog URL rarely moves, and its cache key stays the one
recorded benchmark runs replay.

`LiveDDGSBackend` drops hits that share no word of three letters or more with the query
(`on_topic`): engines pad thin answers with unrelated pages. An engine whose hits are all off
topic counts as no answer, and the next engine is asked.

The web-search agent does not call these directly: `graph/subagents/web_search.WebSearchToolContext` wraps them with per-handoff budgets (see `graph/README.md`).

### Search backend (`search_backend.py`)

`LiveDDGSBackend` asks the ddgs engines one at a time, calling each engine class directly rather
than `DDGS.text`; `RecordedSearchBackend` puts a record/replay cache in front of any backend.
`graph/web_research_cache.py` wires both from `WEB_SEARCH_CACHE_MODE`.

ddgs answers any non-200 page with None and `DDGS.text` turns that into "No results found", so in
the dspy run a host DuckDuckGo had blocked after one query looked like a query nobody had answered,
and the agent stopped researching. Every engine is now a `BlockAwareEngine`: HTTP 202, 403 or 429,
and an empty page that mentions a captcha or challenge (Mojeek serves its captcha with 200), raise
`EngineBlocked`; another non-200 raises `EngineError`.

```
search(query):
    for engine in WEB_SEARCH_BACKENDS:
        skip while it cools down from a block       # WEB_SEARCH_BLOCK_COOLDOWN_S
        EngineBlocked     -> start its cooldown, next engine
        any other error   -> next engine
        hits on topic     -> return them
        no hits           -> an engine answered; next engine
    an engine answered    -> []                       # a real empty answer, never retried
    none answered         -> wait WEB_SEARCH_RETRY_AFTER_S, ask once more, then SearchUnavailable
```

`YahooEngine` parses both layouts Yahoo serves. Chrome fingerprints get `div.relsrch` results,
which ddgs 9.16 reads; Firefox fingerprints get `section.algo-sr`, which ddgs reads as zero results
(0 of 10 on the saved page). In the new layout the title comes from the link's `aria-label`, because
the `h3` also holds the URL breadcrumb, and every field takes its first match, because each section
leaves a `div` open and the parser nests the next result inside it. Links are unwrapped from
`r.search.yahoo.com/.../RU=<url>/RK=...` by ddgs's own post-processing. `tests/unit/fixtures/`
holds one saved result list of each layout.

`NotRecorded` is the error a replay snapshot raises for a lookup it lacks
(`candidate_retrieval.snapshot.SnapshotMiss` subclasses it); the tools answer it with status
`not_recorded`, which the web-search agent does not count as a failure. `fetch_unless_none` is
`cache.fetch` without recording a None answer: an unreadable page or document stays unrecorded, so a
later recording can still read it.

### Settings

| Env var | Default | Applies to |
|---------|---------|------------|
| `LOOKUP_TIMEOUT_SECONDS` | 45 | `web_search`, `read_page` (each lookup runs in a thread with a wall-clock limit) |
| `WEB_SEARCH_BACKENDS` | `auto` | `web_search`: comma-separated engines, asked one at a time until one answers (e.g. `yahoo,duckduckgo`); a name the installed ddgs does not offer is refused. `auto` is `yahoo,duckduckgo,brave,mojeek` (on 2026-10-17 Yahoo and DuckDuckGo answered this host, Brave answered 429 and Mojeek a captcha) |
| `WEB_SEARCH_MIN_INTERVAL_S` | 0 | `web_search`: seconds between two engine requests from the process; engines block a host that sends a burst |
| `WEB_SEARCH_RETRY_AFTER_S` | 0 | `web_search`: when no engine answered (blocked, cooling down or unreachable), wait this long and ask once more; 0 = no second pass. An empty answer is never retried |
| `WEB_SEARCH_BLOCK_COOLDOWN_S` | 300 | `web_search`: seconds an engine that blocked the host is skipped |
| `WEB_SEARCH_MAX_CONCURRENT` | 2 | `web_search`: searches in flight at once; one engine instance per name, built once (parallel client constructions froze the interpreter) |

PyPI metadata and page downloads use a 10 s httpx timeout. Tools return `{"status": "error", "message": "..."}` via `@tool_guard` instead of raising, so the agent can continue.

## Target libraries (`target_inspection.py`, `installed_packages.py`)

`inspect_target_libraries(environment, {"any-llm-sdk": "1.12.1"}, workdir)` writes two scripts into
`workdir` and runs one of them in `environment`: `DockerImage(image)` (`docker run --rm --network
none --user <uid>:<gid> -v <workdir>:/inspect --entrypoint python <image>`) or
`LocalInterpreter(python)`. `environment_for(spec)` picks the image when the spec names one.

```
inspect_targets.py, inside the environment, per distribution:
    not installed                        -> missing
    surface_walk.py in its own process   -> import roots, kinds, signatures, origins
    copy the RECORD files (no .pyc/.so, none over 2 MB) -> workdir/packages/<site-packages path>
```

`surface_walk.py` is `candidate_retrieval.services.runtime_surface.DISTRIBUTION_WALK_SCRIPT` plus a
step that writes what the pipeline needs. Its import roots come from
`importlib.metadata.packages_distributions()` (top_level.txt or RECORD), so `any-llm-sdk` resolves
to `any_llm`. The scripts are named so that they cannot shadow a module they import: a first
version called `inspect.py` replaced the stdlib `inspect`. A failure is returned in `error`, never
raised. Measured on a python:3.12-slim image with any-llm-sdk 1.12.1: 11 s for any-llm-sdk (13,551
names) and its dependency openai (253,974 names); the copied files take 15 MB.

`models.research.TargetLibrarySurface.prompt_listing(max_chars)` renders a surface for a prompt:
root module first, each class or function once under its shallowest public module (identified by
where it is defined), signatures cut at 160 characters, and without private modules, names a
module only imports (`typing.Callable`), and methods inherited from outside the library or present
on more than four classes.

A Maven target is read by `MavenImage(image, tree, modules)` instead (`inspect_maven.sh` in the subject
image, the tree mounted read-only, network on): the version from `mvn dependency:tree` of the scope
modules, the public surface from `javap` on the jar, and as the package view the unpacked sources jars of
the target and of every other compile or runtime artifact of the target's groupId in that tree. A library's
API often spans the artifacts of its group: jackson-databind's `ObjectMapper` takes
`JsonParser.Feature.ALLOW_TRAILING_COMMA` and `TypeReference` from jackson-core and `@JsonProperty` from
jackson-annotations. Other compile dependencies stay out: gson 2.14.0's only one is error_prone_annotations
(static-analysis markers, no API the code calls), and a target like okhttp would bring all of
kotlin-stdlib. The surface (`javap`) still lists only the requested artifact.

`InstalledPackageView(root)` is the read-only view of the copied files: `list_installed_package`,
`read_installed_package_file` (at most 400 lines, rendered as plain text like `read_file`) and
`grep_installed_packages` (`.py`/`.pyi`/`.java`; before 2026-10-18 `.py`/`.pyi` only, so every grep in a
Maven target's sources found nothing), each refusing paths outside the view
(`outside_installed_packages`). `register_installed_packages(repo_root, view_root)` offers it to
the agents of that repository; `installed_package_tools(repo_root)` returns its tools or none.
`StagedWorkspace.tools()` appends them to the fixer's tools, and `invoke_patch_reviewer` to the
reviewer's. The tool descriptions name the top-level folders (`any_llm/`, `any_llm_sdk-1.12.1.dist-info/`).

## Filesystem (`filesystem.py`)

`read_file` refuses binary files (a NUL byte in the first 8 KiB, git's test) with `reason: binary_file`, and returns at most `READ_FILE_MAX_CHARS` (100,000 characters, about 25k tokens) per call, cut at a whole line (a single longer line is cut at the limit); a capped read has `truncated: true` and a `message` naming the `start_line` to continue from. `grep_pattern` skips binary files. One read of a SQLite test database had put about 208k tokens into every later turn of the fixer.

## Repository scope (`repo_scope.py`)

`RepoScopedFileTools(root)` gives the agents their file tools: `read_file`, `grep_pattern` and `compute_diff`, each delegating to the unconfined function after resolving the path (relative paths against the repository root, symlinks followed) and answering `{"status": "error", "reason": "outside_repository"}` for anything outside it and `"reason": "git_metadata"` for anything inside its `.git` directory; `list_files` hides `.git/` and `grep_pattern` drops matches inside it, so the repository's history never reaches an agent. `tools(*names)` builds the `StructuredTool`s with the unconfined tool's description plus the scope rule. The `read_file` tool answers a successful read as plain text (`filesystem.render_read`: a header line with path, line range and notes, then the file text verbatim); as JSON every quote and newline reached the model escaped and came back escaped in `old_string`. Errors stay dicts, and the Python method still returns the dict. The patch reviewer (`patch_reviewer_tools`) gets `read_file` and `grep_pattern` for the target repository; `list_files` is scoped the same way.

The fixer's toolset is `staged_workspace.StagedWorkspace`, a `RepoScopedFileTools` (below). Unconfined, the fixer read `/etc/passwd` and `/proc/self/environ` (the process environment, API keys included) while searching for a clone that had been deleted. Approved patches were already refused outside the target by `graph.utils` when applied.

## Execution (`execution.py`)

`run_tests` runs the test command as given in its own process group, clears `.pytest_cache` first, condenses pytest's warnings summary to one line per distinct warning with its count (`condense_pytest_warnings`), then keeps the last `truncate_tail_lines` lines. Without the condensing, a suite with thousands of warnings left no failure section in the kept tail. On a timeout `stop_process_group` sends SIGTERM to the whole group, then SIGKILL after 10 s: killing only the shell left `docker run` and its test container running (the case study runs its containers with `--init`, so the SIGTERM the docker client forwards reaches the tests).

## Diffs (`diff_tools.py`)

`compute_diff` replaces `old_string` with `new_string` (an empty `new_string` deletes it; `old_string` is required). It works on the LF text `read_file` returns and builds diffs with `unified_diff_text`, which adds the `\ No newline at end of file` marker `patch` needs. `apply_diff` applies them with `patch`: the backup and the restore after a failure are byte-exact, a file that uses CRLF gets CRLF hunk lines, and no `.rej`/`.orig` files are left behind.

## Fixer working copy (`staged_workspace.py`)

`StagedWorkspace(root)` (a `RepoScopedFileTools`) is created once per fixer round and gives the
fixer `list_files`, `read_file`, `grep_files` and `compute_diff`, confined to the target repository, plus the
read-only installed-package tools when the run registered a view for the repository. Edits are
kept in memory; disk is not touched.

```
compute_diff(file, old, new):
    content = staged[file] if file was edited this round else disk content
    check old occurs exactly once in content        # diff_tools.replace_once
    refuse if a .py file parsed before and not after  # reason: syntax_error
    staged[file] = content with old replaced by new
read_file(file)  -> a window of staged[file] or of the disk content, within the read budget;
                    lines already returned since the file last changed get a note instead
grep_files(re)   -> matching lines of the working copy, staged edits included (at most 100)
changed_files()  -> {file: staged content} for files that now differ from disk
```

So the fixer sees its own edits, a repeated edit returns `already_applied`, and edits that
overlap combine; an edit of text an earlier edit replaced fails with a hint to match the edited
version. The fixer subgraph builds one patch per file from `changed_files()`; before, each edit
was checked against the untouched file and the batch builder dropped the wave when edits
overlapped (Gemini 3.8 Flash lost waves on 2 tasks this way). `stage(file, content)` starts a
round from given content: the fixer uses it for the patches of a batch the reviewer sent back.
An edit that turns a parseable `.py` file into one that does not parse is refused with the parser's
line and message, and the working copy stays as it was; on nanobot the reviewer had approved such a
patch and the next test round stopped at collection. A file that did not parse before stays editable.
`added_undefined_names()` lists, per edited Python file, the names the edits use that nothing
defines (pyflakes), compared with the tree before the migration when given, else with disk. The
fixer graph calls it when the round ends, not per edit, because a migration changes an import
before its uses; the names travel on the batch and open the next round's task.

`read_file` returns at most `MAX_READ_LINES` (400) lines per call, with a note to read other
parts by range, and answers a read that lies inside lines already returned (and not edited since)
with a short note naming those ranges instead of the content again; `mark_read` counts the windows
the task already shows (the last round's edited lines) as read. The dspy run re-read `test_lm.py`
36 times and `lm.py` 27 times in five rounds: whole reads of a 4,000-line module cost ~34k tokens each and stay in the
agent's context. Reads are limited to `FIXER_MAX_READS` (default 40) per round; past it
`read_file` answers `budget_exhausted` and tells the fixer to propose edits (Flash's fixer read
80-92 times on five tasks without an edit, 46 of 87 reads on one of them guessing paths that
`list_files` now shows).

`grep_files(pattern, directory)` searches the working copy with a Python regular expression and
does not count against the read budget: the fixer finds what an edit left behind (`litellm\.`)
without reading files to look for it. `compute_diff` with an empty `old_string` on a path that does
not exist creates that file; the batch carries it as a diff against an empty file, which
`graph.utils` applies by creating the file first.

The full-file form of `compute_diff` (`original_content` / `modified_content`) is applied as an
ordinary edit of that text, so an excerpt lands at its real line. When an `old_string` of more
than `LARGE_EDIT_LINES` (60) lines does not match, the error also tells the fixer to edit in
pieces; a long `old_string` that matches is applied. When a multi-line `old_string` starts like
the file but stops matching, `replace_once` adds `first_difference` (the line number, the file's
line and the `old_string` line). Otherwise, when `old_string` is not found, it adds
`closest_line`: the file line most like the first line of `old_string` (difflib ratio ≥ 0.6), so
the agent can see what differs (stray backslashes, indentation).

## Write tools (`write_tools.py`)

`write_file` / `copy_file` refuse the source repository, any path inside `.git`, and any test file name (`utils.source_paths.is_test_path` on the file name: the tools get no repository root, so a parent directory named `tests` cannot be told apart from the workspace's own path). The orchestrator does not expose them (the fixer proposes diffs that `graph.utils` applies through `diff_tools.apply_diff`); test-file edits on that path are governed by `graph/test_edit_gate.py`.
