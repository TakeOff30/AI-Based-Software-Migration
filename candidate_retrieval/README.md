# Candidate retrieval

Find substitute **dependencies** for a project: other libraries, or a safer version
of the same library. Works on **PyPI** and **Maven**.

Two properties shape the design:

- **Reproducible.** Every external lookup goes through a snapshot store, and the
  agents search a frozen corpus instead of the live web. A `replay` run performs no
  network I/O at all.
- **The LLM never ranks.** Agents discover and label candidates and must cite the
  page behind every name. Ordering is a deterministic formula over security metrics.

## Input

| Field | Description |
|-------|-------------|
| `ecosystem` | `pypi` or `maven` |
| `target_repo` | Path to the codebase |
| `library_name` | `pandas`, or `groupId:artifactId` |
| `library_version` | Version currently in use |

## Output

JSON with a ranked `candidates` list plus the path to the run manifest. Each
candidate carries:

- `ref` — ecosystem, name, version
- `kind` — `version` (same library, safer release) or `substitution`
- `relation_label` — `OFFICIAL_SUCCESSOR`, `MODERN_REPLACEMENT`, `COMPETITOR`,
  `VERSION_UPGRADE`
- `gate` — API coverage, prior support, evidence count, and any drop reasons
- `features` — the security columns, **kept separate**, never pre-collapsed
- `security_score` — lower is safer
- `evidence_ids` — corpus `doc_id`s a reader can open
- `rationale_codes` — from the closed He et al. (ESEC/FSE 2021) taxonomy

The pipeline does not guarantee safety. It reports measured columns.

## Pipeline

1. **CodeQL** — which API members the repo calls. One query per language, both
   emitting the same four columns (`filePath`, `startLine`, `endLine`, `memberName`).
   Python matches `API::moduleImport`; Java matches calls into the artifact's own
   packages, which are read from its jar because coordinates do not imply package
   names (`org.apache.httpcomponents:httpclient` ships `org.apache.http`).
2. **Keyword extractor (LLM)** — search terms and angles.
3. **Registry search** — Libraries.io, as a prior.
4. **Version candidates (no LLM)** — OSV advisory ranges give the nearest clean
   release. When a fix lands in a release carrying its own advisory, the next clean
   release is used instead.
5. **Web discovery (Deep Agents)** — the orchestrator delegates `library_search`
   subagents, which return names, relation labels and `evidence_ids`. It is given no
   security data and cannot influence the order. Candidates citing nothing — or
   citing ids that do not resolve — are dropped.
6. **Analogical gate (no LLM)** — drops `UNRELATED`, uncited, yanked and typosquat
   candidates, and anything below `min_coverage`. Coverage is measured against the
   candidate's real API surface (griffe for PyPI, `javap` for Maven). A proposed API
   mapping is *verified* against that surface, so an invented target is rejected.
   The co-migration prior is recorded here as `prior_support` and used only as a
   tie-break — never as a requirement, or cold-start pairs could not win.
7. **Security ranking (no LLM)** — columns are min-max normalised, flipped where
   larger means safer, and weighted. Ties break on coverage, then prior, then name.

## Modes

| Mode | `web_search` backend | Use |
|------|----------------------|-----|
| `live` | DuckDuckGo | Discovery. Supports the cold-start claim. |
| `record` | DuckDuckGo + every hit written to the corpus | Building a snapshot |
| `replay` | BM25 over the frozen corpus | Reproducible runs. No network. |

The corpus holds web pages, not migration records, so recovering a library that has
no recorded migration history is still the agent's own work.

### Corpus layout

```
snapshots/corpus/<snapshot_id>/<ecosystem>/
  meta.json      snapshot id, ecosystem, built_at, n_docs, sha256(docs.jsonl), defaults
  docs.jsonl     {doc_id, url, title, text, origin, anchor_lib, query, fetched_at}
  bm25/          serialised index
  queries.jsonl  build-time queries -> doc ids (analysis only)
```

`doc_id` is the sha256 of the canonical URL, so the same page always gets the same
id. `origin` is `anchored` (per-library pages, which guarantee gold targets are
reachable), `negative` (hard negatives) or `rollout` (pooled from live agent runs).

Retrieval uses `bm25s`. `snapshot/bm25.py` wraps it to add the two things this
pipeline needs on top of scoring: doc ids as the retrieval unit, so a hit can be
cited, and an explicit tie-break on `(-score, doc_id)` so two runs on the same
corpus return the same order. Its tokenizer keeps underscores, so `read_csv` stays
one term instead of splitting into two common words.

## Run

```bash
uv run python -m candidate_retrieval.main pypi ./app pandas 1.5.3
```

```bash
uv run python -m candidate_retrieval.main maven ./app org.apache.httpcomponents:httpclient 4.5.13
```

Useful flags: `--mode {live,record,replay}`, `--snapshot-id`, `--snapshot-dir`,
`--top-k`, `--skip-codeql`, `--manifest`.

Build the prior and a corpus first if you want `replay`:

```bash
uv run python -m candidate_retrieval.datasets.fetch
```

```bash
uv run python -m candidate_retrieval.build_corpus pypi --from-prior --snapshot-id 2026-09-13
```

`--from-prior` anchors on every library the prior mentions, so each known migration
target has pages in the corpus and a miss is attributable to the agent. Pass a
libraries file as well to add distractors.

### LLM provider

Any OpenAI-compatible endpoint or a local Ollama server. `LLM_PROVIDER` picks one;
unset, it is inferred — OpenAI-compatible when `OPENAI_API_BASE` is set, else Ollama.

```bash
# OpenRouter
OPENAI_API_BASE="https://openrouter.ai/api/v1"   # API root, not a full endpoint
OPENROUTER_API_KEY="sk-or-..."                   # OPENAI_API_KEY also accepted
MODEL="openrouter/free"
# Optional, affects OpenRouter's public rankings only:
OPENROUTER_HTTP_REFERER="https://github.com/your-org/your-repo"
OPENROUTER_X_TITLE="agentic-variant-generation"
```

The client appends `/chat/completions` to `OPENAI_API_BASE`, so each call is
`POST https://openrouter.ai/api/v1/chat/completions` with `Authorization: Bearer
$OPENROUTER_API_KEY`, `Content-Type: application/json`, and the two attribution
headers when they are set.

The pipeline needs **tool calling** (the orchestrator delegates through tools) and
**structured output** (every extractor validates against a Pydantic schema). Many
free-tier models provide neither, so check before spending a run:

```bash
uv run python -m candidate_retrieval.smoke
```

It reports the resolved provider and then probes chat, structured output and tool
calling, failing with the provider's own error rather than deep inside an
orchestration. Optional: `LIBRARIES_IO_API_KEY`.

## Run manifest

Every run writes one, under `snapshots/runs/<snapshot_id>/`: the snapshot and corpus
ids, a content hash per data source, the model, the ranking weights, and every
prompt, response and tool call. A run that fails still writes its manifest, with the
error recorded — the pipeline has no silent fallback.

## Configuration

`[candidate_retrieval.ranking]` in `pipeline.toml` sets `min_coverage` and the
per-column weights (see the commented block there). Unknown or non-numeric entries
are ignored with a warning rather than changing the ranking silently.

## Layout

| Path | Role |
|------|------|
| `ecosystems/` | Naming, code prefixes, version order, CodeQL query per ecosystem |
| `snapshot/` | Record/replay store, frozen corpus, BM25, run manifest |
| `services/` | OSV, deps.dev, EPSS/KEV, registry, API surface — all via the store |
| `ranking/` | Gate, feature collection, security score, configuration |
| `graph/` | Keyword extractor, orchestrator and `library_search` subagent |
| `datasets/` | Fetching and fusing the co-migration prior and the import map |
| `codeql_pack/{python,java}/` | One CodeQL pack per language |

`tools/search_backend.py` lives at the repo root because `tools.knowledge.web_search`
depends on the abstraction; the corpus implementation stays in this module.

## Docker

```bash
docker build -f candidate_retrieval/Dockerfile -t candidate-retrieval .
```

The image carries the CodeQL CLI, both query packs and a JDK (the Java extractor
needs one). Run against a mounted repo:

```bash
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11435 \
  -e MODEL=gemma4:31b-cloud \
  -e LIBRARIES_IO_API_KEY \
  -v "$(pwd)/workspace:/workspace" \
  candidate-retrieval \
  pypi /workspace/repos/source/brmc__shortbus watchdog 0.8.3
```

## Co-migration prior

Migrations developers actually performed are the signal every mining-based
recommender is built on. Three published datasets are fused into one directional
index:

| Dataset | Ecosystems | Licence | Contributes |
|---------|-----------|---------|-------------|
| SALM (Gu, He, Zhou; SANER 2023) | PyPI, Maven | MIT | 7,642 Python + 20,099 Java migration commits |
| PyMigBench 2.0 (Islam et al.) | PyPI | MIT | 321 curated, manually validated migrations |
| MigrationHelper GT (He et al.; SANER 2021) | Maven | **GPL-3.0** | 4,376 mined rules, 787 confirmed |

```bash
uv run python -m candidate_retrieval.datasets.fetch
```

Clones each repository, records its commit SHA, and writes
`data/priors/comigration_prior.json`. Current totals: **4,155 pairs** (3,361 Maven,
794 PyPI) from 48,795 observations. Sanity checks: `pyyaml → ruamel-yaml`,
`nose → pytest` (156 observations), `junit:junit → junit-jupiter-engine` (722).

`support` is **directional** — `requests → httpx` says nothing about the reverse,
matching SALM's finding that migrations are largely one-way. `ruleCount` becomes
that many observations, so a rule seen across many projects outweighs one seen once.

**Licence.** MigrationHelper is GPL-3.0, so the fused prior is GPL-derived.
`--mit-only` omits it and yields an MIT-only prior (3,645 pairs) at the cost of the
Maven rules. `data/priors/` is git-ignored either way; rebuild it locally.

Splits for evaluation: `holdout(pairs)` makes named pairs cold-start,
`before(timestamp)` gives a temporal split, `without_provenance({...})` ablates a
whole dataset.

SALM also ships a mined distribution→import map (~9.3k entries), loaded
automatically from `data/priors/salmc/`. Without it only the packages listed in
`utils.code_retrieval.IMPORT_NAME_OVERRIDES` have overrides, and every other divergence makes the CodeQL query match nothing and
report zero usage *with no error*.

## Not implemented yet

- **Rollout pooling.** `build_corpus` writes anchored and negative pages; pooling
  pages from live agent runs needs a run in `record` mode per source library.
- **LLM API mapping.** The gate accepts a `propose_mapping` callable and verifies
  its output, but no mapper is wired in, so substitution coverage is currently
  measured by direct member matching.

## Runtime API surface (`services/runtime_surface.py`)

`PyPIApiSurface` reads a distribution statically with griffe and never imports it, which is
what ranking untrusted candidates needs. The migration pipeline's `annotate_manifest` node
asks a different question about a package the user already depends on: does this member still
exist at the new version? For that, `PyPIRuntimeSurface` installs the version into a scratch
virtualenv (`uv venv --python <ver>`; the migration's interpreter first, then 3.12 down to 3.8 so
old releases find a wheel), first with `--exclude-newer <release date + 1 day>` so its dependencies
resolve as they were when it shipped (Flask-JWT-Extended 3 does not import against Flask 3), then
with latest dependencies, and walks every module with `dir()`, one class level deep, skipping test
packages. A failed extraction is not recorded, so it is retried on the next run. It sees
C-extension members and namespaces built at import time, which griffe cannot (numpy 2.0's
`ndarray` is only visible this way). The walk also records the parameters of every callable
(`inspect.signature`, as `[name, kind, has_default]`; C builtins without a signature have none),
so `graph/api_status` can report parameter changes of members that kept their name. Results are
recorded under `api_surface_runtime_v2/` in the snapshot store as `{"names": [...], "params":
{path: [...]}}`, one entry per `pypi/<name>@<version>`; recordings made before parameters were
extracted (`api_surface_runtime/`) are not read for PyPI and are rebuilt on first use.

The script is built from parts: `DISTRIBUTION_WALK_SCRIPT` is the walk over a distribution's
import roots with no output step, and `INTROSPECT_SCRIPT` adds the step that writes `names` and
`params`. The walk also fills `kinds` (module, class, exception, function, attribute), signature
strings and `origins` (where each class or function is defined); the migration pipeline appends its
own output step to read the target library of a substitution inside the test image
(`tools/target_inspection.py`). What this module records is unchanged.

`PythonStdlibSurface` does the same for the interpreter: `uv python install <version>` and the
same walk over every stdlib module (today's `sys.stdlib_module_names` plus the modules removed in
3.x such as `imp` and `distutils`, minus GUI and side-effect modules), recorded as a name list
under `api_surface_runtime/` as `python@<version>`. Versions `uv` cannot provide (3.6, 3.7) are judged through the oldest
installable Python newer than them. Its `resolves(version, paths)` runs a probe on that
interpreter for given dotted paths (import the longest importable prefix, `getattr` the rest),
which sees what `dir()` cannot: names served by a module `__getattr__` and members of instances.

