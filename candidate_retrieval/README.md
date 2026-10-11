# Candidate retrieval

Find substitute **dependencies** for a project: other libraries, or a safer version
of the same library. Works on **PyPI** and **Maven**.

Two properties shape the design:

- **Reproducible.** Every external lookup goes through a snapshot store. A `replay`
  run performs no network I/O at all and prints the same candidates byte for byte.
- **No LLM by default.** Candidates come from data records: OSV advisory ranges, the
  co-migration prior and Libraries.io. Every substitute cites the record behind it.
  Ordering is deterministic: API fit first, then a formula over security metrics.

## LLM discovery is disabled by default

The LLM path (keyword extractor, a Libraries.io search on its keywords, and the Deep
Agents orchestrator with its `library_search` subagents) is still in the module, but a
run only builds it with `--llm-discovery`. Without the flag, `candidate_retrieval.graph`
and `candidate_retrieval.run` are never imported. It is off for three reasons:

- **Package hallucination.** A model can name a package that does not exist, and an
  attacker can register that name (slopsquatting).
- **Search poisoning.** The agents read web pages, and anyone can publish a page that
  recommends a malicious package.
- **Non-reproducible output.** Sampling changes the candidates from run to run, so a
  result cannot be re-derived from the snapshot.

To turn it back on, pass `--llm-discovery` and configure a model (see
[LLM provider](#llm-provider)). In `replay` mode the agents then search the frozen
corpus, and the manifest records the model, the corpus id, and every prompt and tool call.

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
- `warnings` — every unfixed flaw on the recommended release, with its EPSS score when
  FIRST has one. Only the returned candidates carry them, and they are never scored
- `evidence_ids` — ids of the records behind a substitute, resolved in the output's
  `evidence` list (dataset URL for the prior, package URL and rank for Libraries.io).
  With `--llm-discovery`, web candidates cite corpus `doc_id`s instead.
- `rationale_codes` — from the closed He et al. (ESEC/FSE 2021) taxonomy

The pipeline does not guarantee safety. It reports measured columns.

## Pipeline

1. **CodeQL** — which API members the repo calls. One query per language, both
   emitting the same four columns (`filePath`, `startLine`, `endLine`, `memberName`).
   Python matches `API::moduleImport`; Java matches calls into the artifact's own
   packages, which are read from its jar because coordinates do not imply package
   names (`org.apache.httpcomponents:httpclient` ships `org.apache.http`).
   `Ecosystem.used_members` turns the rows into the member list the gate measures
   coverage against. For PyPI it keeps only rows whose `apiPath` is an attribute
   chain from the library's own import (`moduleImport("yaml").getMember("safe_load")`).
   The query also reaches returned values, subclasses, annotated instances and other
   libraries' nodes, which put `dict.get` under PyYAML and pydantic model fields
   under FastAPI (51 members, 17 of them FastAPI's). Instance methods such as
   `FastAPI().include_router` are dropped with them; the query itself keeps them,
   because the migration reviewer (`graph/codeql_code_reviewer.py`) runs the same
   query and needs them as breaking-change surface. Each member is the dotted path
   from the import root (`responses.HTMLResponse`), and the query's row for every
   shorter node of the chain on the same line (`responses`) is dropped. Flask < 1.0's
   `flask.ext.*` namespace redirected to extension distributions (`flask.ext.login` is
   Flask-Login), so its members are dropped too: on sms2fa-flask they were 11 of 26,
   and no Flask substitute can cover them.
   The gate then reads the members against the source library's own surface: a method
   of a built-in type called on one of its data attributes counts as that attribute.
   nanobot calls `litellm.model_cost.items()`, and `model_cost` is a dict, so `items`
   is in no release's surface; nanobot's 7 LiteLLM members become 5, and LiteLLM 1.96.2
   now covers all of them instead of 4. `requests.api.get` stays (`api` is a module), and
   Flask's `request.form` stays (`form` is no built-in method).
2. **Candidate providers** (`providers.py`). Each implements `CandidateProvider` from
   `pipeline.py` and returns candidates plus the `Evidence` they cite:

   | Provider | Kind | Label | Evidence |
   |----------|------|-------|----------|
   | `OsvVersionProvider` | version | `VERSION_UPGRADE` | none needed |
   | `PriorProvider` | substitution | `MODERN_REPLACEMENT` | one per dataset that recorded the pair, with its support |
   | `LibrariesIoProvider` | substitution | `COMPETITOR` | package URL and rank, one per keyword |
   | `LlmWebProvider` (`--llm-discovery` only) | substitution | from the LLM | corpus `doc_id`s |

   - OSV advisory ranges give the nearest clean release. When a fix lands in a release
     carrying its own advisory, the next clean release is used instead.
     Only published final releases are proposed (`RegistryService.stable_versions`): an
     OSV `fixed` boundary can name a release that was removed (django 1.11.19, 2.0.11 and
     2.1.6 return 404 on PyPI) or a pre-release (1.7c3). Such a version is not in OSV's
     `versions` lists, so it looked clean, and its surface could not be installed, so it
     counted as a full fit and ranked first.
   - The prior proposes every target `FusedPairIndex.targets()` knows for the source.
   - Libraries.io is queried with the source project's own keywords, read from its
     project page (`GET /api/{platform}/{name}`). No keywords, no search. Both lookups
     go through the snapshot store; the search needs `LIBRARIES_IO_API_KEY`.
3. **Pinning.** A substitute named without a version gets its latest stable release
   (PyPI JSON `info.version`; the highest non-pre-release in Maven Central's
   `maven-metadata.xml`). Without a version no advisory or Scorecard lookup applies,
   so an unpinned candidate would score as perfectly safe, and a Maven one has no jar
   to measure. A name the registry does not know stays unpinned.
4. **Merge.** One candidate per `(name, version)`. The first provider to name it sets
   its kind and label; sources and evidence are unioned.
5. **Analogical gate (no LLM)** — drops `UNRELATED`, uncited, yanked and typosquat
   candidates, and anything below `min_coverage`. Coverage is measured against the
   candidate's real API surface (griffe for PyPI, `javap` for Maven). A member must
   start at module level there too: `yaml.dump` is not covered by `numpy.bool.dump`,
   a method of a class, but `responses.HTMLResponse` is covered by
   `starlette.responses.HTMLResponse`. The surface leaves out
   copies of other libraries the candidate ships under a `vendor` or `vendored`
   package (dynaconf bundles ruamel.yaml and scored 1.0 against PyYAML through it).
   Re-exports count as the candidate's API: `fastapi.responses.RedirectResponse` is
   Starlette's class. The candidate is installed with its dependencies (wheels only, so
   no dependency's build script runs; without dependencies if that fails), and when a
   re-export points into a package griffe has not loaded, that package is loaded and the
   surface collected again, up to three packages deep. An imported name is public when
   the module lists it in `__all__` or imports it as `from x import Y as Y`
   (`griffe-public-redundant-aliases`). FastAPI 0.143.0 went from 923 objects to 5,268.
   A module the walk is already inside is not walked again: litellm/main.py has
   `import litellm`, and litellm 1.96.2 listed 19,034 of its 58,045 objects a second time
   under `litellm.litellm...`.
   Each `ApiObject` holds the path, kind, parameter names, a signature such as
   `(code, *args, **kwargs)` and the first paragraph of its docstring, all read
   statically. Surfaces recorded before October 2026 have empty signatures and
   docstrings until they are re-recorded.
   The release is installed for a Python version its `requires_python` allows
   (`uv pip install --python-version`), newest first, when the running interpreter is
   excluded. griffe never imports it, so the interpreter does not matter: quart 0.23.1
   needs Python >= 3.13 and had an empty surface under 3.12. In the 2026-10-01
   evaluation 4 of the 108 empty PyPI surfaces had this cause.
   With `--llm-mapping`, members a substitute does not expose by name are mapped
   (see [API mapping](#api-mapping---llm-mapping)); every mapped target exists in the
   candidate's surface, and coverage counts name matches plus mapped members.
   The co-migration prior is recorded here as `prior_support`.
   Two advisory facts also drop a candidate (`ranking/advisories.py`): a CVE open on
   the pinned release that is on CISA's Known Exploited Vulnerabilities catalog, and
   an OpenSSF malicious-package report (OSV ids starting `MAL-`).
   A substitute is also dropped when the source library is in its deps.dev dependency
   graph, directly or transitively: migrating to it would still install the source
   library. For nanobot, 5 of 13 LiteLLM substitutes that passed were such wrappers
   (superagentx mapped `acompletion` to its own `LiteLLMClient`). A release deps.dev has
   no graph for is not checked, and dependencies behind an optional extra are not seen.
   A candidate already dropped for any reason is measured by name only, so the mapper
   spends no LLM calls on it.
6. **Ranking (no LLM)** — candidates are grouped into coverage bands of 0.1, best fit
   first, so a library that cannot replace the source never wins on security alone.
   A version candidate whose surface could not be extracted counts as a full fit: it
   is the source library itself. Inside a band, four columns are min-max normalised
   across the candidates, flipped where larger means safer, and weighted. A missing
   value counts as 0.5. Ties break on exact coverage, then prior, then name.

   | Column | Source | Weight |
   |--------|--------|--------|
   | `added_dependencies` | deps.dev dependency graph, minus the source's; compared as `log(1 + n)` so one heavy candidate does not flatten the rest | 1.5 |
   | `scorecard_maintained` | OpenSSF Scorecard, High risk level | 1.5 |
   | `scorecard_code_review` | OpenSSF Scorecard, High risk level | 1.5 |
   | `scorecard_security_policy` | OpenSSF Scorecard, Medium risk level | 1.0 |

   Advisory counts, CVSS sums and EPSS are not scored. On a latest release they are
   almost always zero (3 of 497 kept candidate versions in the 2026-10-01 evaluation),
   and when they are not they mostly reflect how many databases recorded a flaw.
   Dependent counts are left out because they measure popularity.

### Open advisories

`OSVService.vulnerabilities_on` merges the OSV records that name each other as
aliases into one flaw, named by its CVE: flask 0.10.1 has 8 records for 4 flaws. A
flaw is open when any record that can be evaluated says so. A record whose range
boundary PEP 440 cannot parse (PYSEC's `last_affected: 2.10.0-NA` on apache-airflow
and torch) has no say, so the GHSA record of the same flaw decides; when no record
can be evaluated, the flaw is reported as `unknown`. `open_vulns` and
`fixed_versions_after` apply the same rule, so such a record no longer blocks a clean
version candidate.

### Scorecard

The three checks come from deps.dev when OpenSSF's weekly scan covers the repository.
That scan only covers about a million critical projects, so 128 of the 497 kept
candidate versions in the 2026-10-01 evaluation had no Scorecard (altair among them).
For those, `ScorecardService` finds the repository (deps.dev's source link, else the
PyPI project links) and runs the Scorecard CLI on it with only the three checks. The
CLI needs `GITHUB_AUTH_TOKEN` and supports GitHub and GitLab only, so ruamel-yaml on
SourceForge stays unscored. On that evaluation this scored 92 more candidates, from
74% to 93% coverage. A check Scorecard cannot decide (-1) counts as missing. CLI
results go through the snapshot store, because Maintained looks at the last 90 days.

`CandidateRetrievalPipeline.trace()` returns every stage's output, dropped candidates
and their drop reasons included; `run()` returns the top `k` and the evidence they cite.

## Modes

| Mode | Snapshot store | `web_search` backend (`--llm-discovery` only) |
|------|----------------|-----------------------------------------------|
| `live` | calls through | DuckDuckGo |
| `record` | calls through once, keeps every answer | DuckDuckGo + every hit written to the corpus |
| `replay` | serves recorded answers only, fails on a miss | BM25 over the frozen corpus |

CodeQL rows are recorded too, under the repo's commit and a hash of the query. Java
extraction (`--build-mode=none`) downloads the project's dependency jars from Maven
Central to resolve types; offline it found 0 usage rows where online it found 71, so a
Maven replay must not re-run it. A repo with uncommitted changes is analysed fresh and
not recorded.

The corpus below is only read with `--llm-discovery`. It holds web pages, not
migration records, so recovering a library that has no recorded migration history is
still the agent's own work.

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
`--top-k`, `--skip-codeql`, `--manifest`, `--no-prior`, `--llm-mapping`, `--llm-discovery`.

`--skip-codeql` leaves no used members to cover, so every substitute fails the gate's
coverage check and only version candidates remain.

Build the prior first:

```bash
uv run python -m candidate_retrieval.datasets.fetch
```

With `--llm-discovery`, a `replay` run also needs a corpus:

```bash
uv run python -m candidate_retrieval.build_corpus pypi --from-prior --snapshot-id 2026-09-13
```

`--from-prior` anchors on every library the prior mentions, so each known migration
target has pages in the corpus and a miss is attributable to the agent. Pass a
libraries file as well to add distractors.

### LLM provider

Only used with `--llm-discovery`. Any OpenAI-compatible endpoint or a local Ollama server. `LLM_PROVIDER` picks one;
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
orchestration.

## Run manifest

Every run writes one, under `snapshots/runs/<snapshot_id>/`: the snapshot id, a
content hash per data source and the ranking weights. With `--llm-discovery` it also
holds the model, the corpus id, and every prompt, response and tool call; without it
`model` is `null`. A run that fails still writes its manifest, with the error recorded.

## Configuration

`[candidate_retrieval.ranking]` in `pipeline.toml` sets `min_coverage` and the
per-column weights (see the commented block there). Unknown or non-numeric entries
are ignored with a warning rather than changing the ranking silently.

## Layout

| Path | Role |
|------|------|
| `ecosystems/` | Naming, code prefixes, version order, CodeQL query per ecosystem |
| `pipeline.py` | `CandidateProvider`, the merge, pinning, gate and ranking in order |
| `providers.py` | The four candidate providers |
| `evaluate.py` | Evaluation harness on PyMigBench migrations (see [Evaluation](#evaluation)) |
| `snapshot/` | Record/replay store, frozen corpus, BM25, run manifest |
| `services/` | OSV, deps.dev, EPSS/KEV, registry, Libraries.io, API surface, Scorecard CLI — all via the store |
| `ranking/` | Gate, API mapping, advisory drops and warnings, feature collection, security score, configuration |
| `prototypes/` | Measurements that informed a design, not used by the pipeline (`shortlist_recall.py`) |
| `graph/` | LLM path: keyword extractor, orchestrator and `library_search` subagent |
| `datasets/` | Fetching and fusing the co-migration prior and the import map |
| `codeql_pack/{python,java}/` | One CodeQL pack per language |

`tools/search_backend.py` lives at the repo root because `tools.knowledge.web_search`
depends on the abstraction; the corpus implementation stays in this module.

## Docker

```bash
docker build -f candidate_retrieval/Dockerfile -t candidate-retrieval .
```

The image carries the CodeQL CLI, both query packs, a JDK (the Java extractor
needs one) and the Scorecard CLI. CodeQL ships no Linux arm64 build, so on Apple Silicon add
`--platform linux/amd64` to both `docker build` and `docker run`. Run against a mounted repo:

```bash
docker run --rm \
  -e LIBRARIES_IO_API_KEY -e GITHUB_AUTH_TOKEN \
  -v "$(pwd)/workspace:/workspace" \
  -v "$(pwd)/data:/app/data" \
  -v "$(pwd)/snapshots:/app/snapshots" \
  candidate-retrieval \
  pypi /workspace/repos/source/brmc__shortbus watchdog 0.8.3
```

With `--llm-discovery`, also pass the model settings, for example
`--add-host=host.docker.internal:host-gateway -e OLLAMA_BASE_URL=http://host.docker.internal:11435 -e MODEL=gemma4:31b-cloud`.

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

## Evaluation

`evaluate.py` runs the default pipeline on PyMigBench migrations. Each record gives a
source library S, the target G the developers chose, the repository and the migration
commit. For each one:

```
check out the parent of the migration commit       # the project before it migrated
version of S = its `==` pin in requirements*.txt, setup.py, setup.cfg or pyproject.toml,
               else the highest final release uploaded before the commit date
used members = CodeQL rows; PyMigBench's source_apis when CodeQL finds none
run three times:
    A  full prior
    B  prior.holdout({(pypi, S, G)})               # G is cold-start
    C  like B, with min_coverage 0                 # separates discovery losses from gate losses
```

It tries one migration per library pair, pairs in a seeded order, until `--n` (30) have
run, and skips a record whose repository or commit is gone. Each run writes one row to
`evaluation/results/candidate_retrieval_<timestamp>.jsonl` (gold target generated? kept?
drop reasons, rank, candidates per provider, top pick against the source on each
Scorecard check, time, store lookups) and a markdown summary beside it. `safer` means
better on at least one of the three Scorecard checks and worse on none; a missing
check is not compared. `--resume <jsonl>` keeps the migrations a stopped run finished and runs the
rest. In `record` mode a lookup that fails is not stored, so a later configuration can
succeed where an earlier one failed; a second pass with `--mode replay` gives every
configuration the same data. It needs CodeQL, so run it in the image:

```bash
docker run --rm --platform linux/amd64 --entrypoint uv \
  -e LIBRARIES_IO_API_KEY -e GITHUB_AUTH_TOKEN \
  -v "$(pwd)/data:/app/data" -v "$(pwd)/snapshots:/app/snapshots" \
  -v "$(pwd)/workspace:/app/workspace" -v "$(pwd)/evaluation/results:/app/evaluation/results" \
  candidate-retrieval run python -m candidate_retrieval.evaluate --n 30
```

## Not implemented yet

- **Rollout pooling.** `build_corpus` writes anchored and negative pages; pooling
  pages from live agent runs needs a run in `record` mode per source library.

## API mapping (`--llm-mapping`)

Substitutes that rename their API (Flask `abort` -> FastAPI `HTTPException`) match
no member by name. `ranking/api_mapping.py` maps them; the gate calls it only for a
substitution's members that do not match by name.

```
for each member the candidate lacks by name:
    query     = "flask.abort(status, *args, **kwargs) | function | Raises an HTTPException ..."
    shortlist = 10 candidate objects with the highest cosine similarity (jina code embedding)
    choice    = LLM picks an option number, or null for no equivalent   # 5 members per call
                and says whether the candidate serves the source's purpose at all
    nothing is mapped when any call says it does not
    target    = shortlist[choice]            # so it always exists in the candidate
    rejected when the member is callable and the target is not (a class counts as callable)
coverage = (name matches + mapped members) / used members
```

- The purpose question exists because the LLM maps whatever it is shown: without it,
  click (a command-line toolkit) covered 8 of sms2fa-flask's 15 Flask members
  (`flash` -> `click.echo`, `redirect` -> `click.launch`), and scrapy, gradio and
  cassandra-driver passed the gate for Django. Each answer is a JSON object
  `{"same_purpose": ..., "choices": {member: option or null}}`; asked for a list of
  `{member, choice}` entries, gemma4 answered with a flat object every time.
- The query side is the source library's surface read with `include_imported=True`:
  Flask 0.10.1's `abort` is Werkzeug's, imported into `flask` without being
  re-exported, and without its docstring `HTTPException` was not in the shortlist.
  A member with no entry (`request.form`, an attribute of a proxy) is described by its
  dotted path alone.
- The candidate side is de-duplicated: one entry per object re-exported under several
  paths (transformers lists 1.48M paths for 19k objects).
- Each (source, candidate, members, prompt) result is recorded under `api_mapping/`, with
  every member's shortlist, the LLM's choice and the target, so a replay needs neither
  the model nor the LLM, and the mapping can be reviewed. The kept mapping is also in
  the output, as `gate.api_mapping`.
- The embedding model is `jinaai/jina-embeddings-v2-base-code`, pinned to a model
  revision and to a revision of the repository holding its code, which runs on load
  (`trust_remote_code`). Inputs are cut to 512 tokens. It needs the `mapping` extra
  (`uv sync --extra mapping`: sentence-transformers < 6 and transformers < 5, which the
  model's code requires); the Docker image does not include it. The LLM is the one
  [LLM provider](#llm-provider) configures, at temperature 0.

Why jina: `prototypes/shortlist_recall.py` ranks a target library's whole surface
against 325 API pairs mined by PyMigBench and counts the true target in the top 10.

| Ranker | recall@10 | pairs with different names (229) |
|--------|-----------|----------------------------------|
| Pig (difflib on names, Hungarian matching on parameters) | 0.60 | 0.43 |
| bge-base-en-v1.5 (general text) | 0.64 | 0.51 |
| CodeRankEmbed | 0.66 | 0.53 |
| jina-embeddings-v2-base-code | 0.70 | 0.58 |
| Pig + jina (reciprocal rank fusion) | 0.66 | 0.52 |

Known misses: argparse `add_argument` -> click `option` (jina rank 73) and Flask 0.10.1
`Flask` -> `FastAPI` (not in the top 10). A real but wrong API chosen by the LLM passes
verification; only the kind check limits it.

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
`ndarray` is only visible this way). Results are recorded under `api_surface_runtime/` in the
snapshot store, one entry per `pypi/<name>@<version>`.

