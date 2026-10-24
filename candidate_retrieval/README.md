# Candidate retrieval

Find substitute **dependencies** for a project: other libraries, or a safer version
of the same library. Works on **PyPI** and **Maven**.

Two properties shape the design:

- **Reproducible.** Every external lookup goes through a snapshot store. A `replay`
  run performs no network I/O at all and prints the same candidates byte for byte.
- **Candidates come from data records only.** OSV advisory ranges, the co-migration
  prior and Libraries.io propose them, and every substitute cites the record behind it.
  An LLM is used in one place, to choose API mappings for renamed members
  ([API mapping](#api-mapping)); its answers are recorded, so a replay needs no model.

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
- `relation_label` — `VERSION_UPGRADE` (OSV), `MODERN_REPLACEMENT` (prior),
  `COMPETITOR` (Libraries.io)
- `gate` — API coverage, the API mapping behind it, prior support, evidence count, and
  any drop reasons
- `features` — the security columns, **kept separate**, never pre-collapsed
- `security_score` — lower is safer
- `warnings` — every unfixed flaw on the recommended release, with its EPSS score when
  FIRST has one. Only the returned candidates carry them, and they are never scored
- `evidence_ids` — ids of the records behind a substitute, resolved in the output's
  `evidence` list (dataset URL for the prior, package URL and rank for Libraries.io).

The pipeline does not guarantee safety. It reports measured columns.

## Pipeline

1. **CodeQL** — which API members the repo uses. One query per language, both
   emitting the same four columns (`filePath`, `startLine`, `endLine`, `memberName`).
   Python matches `API::moduleImport`; Java matches uses of types in the artifact's own
   packages, which are read from its jar because coordinates do not imply package
   names (`org.apache.httpcomponents:httpclient` ships `org.apache.http`).
   A Java use is a call (`JSON.parseObject`), an annotation (`JSONField`), a type
   written in a declaration, cast or type argument (`TypeReference`), or a field access
   (`SerializerFeature.SortField`); each Java row also carries `useKind` (`call`,
   `annotation`, `type`, `field`). A type that qualifies a call or a field access
   (`JSON` in `JSON.parseObject`) is reported by that use only. Imports are not uses.
   Names come from source declarations, as javap writes them:
   `new TypeReference<Map<String, X>>() {}` is `TypeReference`, not one member per type
   argument. The query selected calls only before; dolphinscheduler's
   `ResourceComponent.java` (`@JSONType`, `@JSONField`, no call) was in no row, and its
   migration met the file as 24 compile errors. Only rows in `.java` files are kept:
   buildless extraction reports the constant in
   `@JSONType(naming = PropertyNamingStrategy.CamelCase)` at line 0 of a `.class` file
   that does not exist. On dolphinscheduler's scope modules (base c8ab27ac, CodeQL 2.27.0)
   the main-source rows went from 113 sites in 16 files to 135 sites in 18 files: 10
   annotation sites, all in `ResourceComponent.java`, and 12 type-use sites on lines with
   no call. Members went from 13 to 19 (`JSONField`, `JSONType`, `JSONObject`,
   `JSONArray`, `TypeReference`, `SerializerFeature.SortField`); the call members did not
   change.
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
5. **Analogical gate** — drops uncited, yanked and typosquat
   candidates, and anything below `min_coverage`. Coverage is measured against the
   candidate's real API surface (griffe for PyPI, `javap` for Maven; public fields are
   attributes there, so a release covers its own `SerializerFeature.SortField`). A member must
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
   Members a substitute does not expose by name are mapped (see
   [API mapping](#api-mapping)); every mapped target exists in the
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
6. **Ranking** — candidates are grouped into coverage bands of 0.1, best fit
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

| Mode | Snapshot store |
|------|----------------|
| `live` | calls through |
| `record` | calls through once, keeps every answer |
| `replay` | serves recorded answers only, fails on a miss |

CodeQL rows are recorded too, under the repo's commit and a hash of the query. Java
extraction (`--build-mode=none`) downloads the project's dependency jars from Maven
Central to resolve types; offline it found 0 usage rows where online it found 71, so a
Maven replay must not re-run it. A repo with uncommitted changes is analysed fresh and
not recorded.

## Run

```bash
uv run python -m candidate_retrieval.main pypi ./app pandas 1.5.3
```

```bash
uv run python -m candidate_retrieval.main maven ./app org.apache.httpcomponents:httpclient 4.5.13
```

Useful flags: `--mode {live,record,replay}`, `--snapshot-id`, `--snapshot-dir`,
`--top-k`, `--skip-codeql`, `--manifest`, `--no-prior`.

`live` and `record` runs need a configured model (see [LLM provider](#llm-provider)) and
stop at once without one; a `replay` run does not.

`--skip-codeql` leaves no used members to cover, so every substitute fails the gate's
coverage check and only version candidates remain.

Build the prior first:

```bash
uv run python -m candidate_retrieval.datasets.fetch
```

### LLM provider

The model that chooses API mappings comes from the repository's shared LLM settings
(`utils/llm_config.py`, the same as the migration pipeline): `LLM_PROVIDER` (`ollama`,
`vllm`, `openrouter` or `gemini`) and `MODEL`, from the environment or `[llm]` in
`pipeline.toml`. For example:

```bash
LLM_PROVIDER=gemini
MODEL=gemini-3.8-flash
GEMINI_API_KEY=...
```

The model must support structured output: each answer is validated against a Pydantic
schema. On the PyMigBench agreement measurement gemini-3.8-flash did best (see
[API mapping](#api-mapping)); gemma4:31b-cloud through Ollama also works
(`--add-host=host.docker.internal:host-gateway -e OLLAMA_BASE_URL=http://host.docker.internal:11434 -e MODEL=gemma4:31b-cloud`
in Docker).

## Run manifest

Every run writes one, under `snapshots/runs/<snapshot_id>/`: the snapshot id, a
content hash per data source, the ranking weights, the model, and every prompt and
response of the API-mapping LLM. A run that fails still writes its manifest, with the
error recorded.

## Configuration

`[candidate_retrieval.ranking]` in `pipeline.toml` sets `min_coverage` and the
per-column weights (see the commented block there). Unknown or non-numeric entries
are ignored with a warning rather than changing the ranking silently.

## Layout

| Path | Role |
|------|------|
| `ecosystems/` | Naming, code prefixes, version order, CodeQL query per ecosystem |
| `pipeline.py` | `CandidateProvider`, the merge, pinning, gate and ranking in order |
| `providers.py` | The three candidate providers |
| `evaluate.py` | Evaluation harness on PyMigBench migrations (see [Evaluation](#evaluation)) |
| `snapshot/` | Record/replay store, run manifest |
| `services/` | OSV, deps.dev, EPSS/KEV, registry, Libraries.io, API surface, Scorecard CLI — all via the store |
| `ranking/` | Gate, API mapping, advisory drops and warnings, feature collection, security score, configuration |
| `prototypes/` | Measurements that informed a design, not used by the pipeline (`shortlist_recall.py`, `mapping_agreement.py`) |
| `datasets/` | Fetching and fusing the co-migration prior and the import map |
| `codeql_pack/{python,java}/` | One CodeQL pack per language |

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

A `record` or `live` run also needs the model settings, for example
`--add-host=host.docker.internal:host-gateway -e OLLAMA_BASE_URL=http://host.docker.internal:11434 -e MODEL=gemma4:31b-cloud`.
The image holds a CPU build of torch for the embedding model; under `linux/amd64`
emulation on Apple Silicon, embedding a large surface is slow.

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
automatically from `data/priors/salmc/`. A distribution it does not list gets its
import roots from its own wheel (`services/api_surface.PyPIWheelImportRoots`): the
smallest wheel of the pinned release, preferring a pure-Python one, is downloaded and
its `*.dist-info/top_level.txt` read; a wheel without that file (hatchling, flit) gives
its top-level packages and modules from the archive's file list, the same list RECORD
holds. `*.dist-info`, `*.data` and names starting with `_` are left out. The roots are
recorded under `wheel_import_roots/` in the snapshot store, one entry per
`pypi/<name>@<version>`; a release without a wheel is recorded as `[]`, and a network
error is raised, not recorded. Only when the wheel gives nothing do the packages listed
in `utils.code_retrieval.IMPORT_NAME_OVERRIDES` and then the distribution name apply.
A wrong guess makes the CodeQL query match nothing and the griffe surface empty *with
no error*: `any-llm-sdk` installs `any_llm`, and was dropped at coverage 0.00 under the
name guess `any_llm_sdk`. Snapshots recorded before this lookup lack its entries, so
replaying one raises `SnapshotMiss` where a library outside the map is pinned, and API
surfaces recorded under a wrong root stay empty until re-recorded.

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
  --add-host=host.docker.internal:host-gateway \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11434 -e MODEL=gemma4:31b-cloud \
  -v "$(pwd)/data:/app/data" -v "$(pwd)/snapshots:/app/snapshots" \
  -v "$(pwd)/workspace:/app/workspace" -v "$(pwd)/evaluation/results:/app/evaluation/results" \
  candidate-retrieval run python -m candidate_retrieval.evaluate --n 30
```

## API mapping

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
- Java type, annotation and field members are mapped like calls, not filtered out.
  Each is an edit the migration must make (`@JSONField` becomes Gson's `@SerializedName`),
  so a substitute without an equivalent covers less of the project. An annotation type
  is a class in the javap surface, so it maps only to a class or method.
- The candidate side is de-duplicated: one entry per object re-exported under several
  paths (transformers lists 1.48M paths for 19k objects).
- Each (source, candidate, members, prompt) result is recorded under `api_mapping/`, with
  every member's shortlist, the LLM's choice and the target, so a replay needs neither
  the model nor the LLM, and the mapping can be reviewed. The kept mapping is also in
  the output, as `gate.api_mapping`.
- The embedding model is `jinaai/jina-embeddings-v2-base-code`, pinned to a model
  revision and to a revision of the repository holding its code, which runs on load
  (`trust_remote_code`). Inputs are cut to 512 tokens. The model's code requires
  transformers < 5. The LLM is the one [LLM provider](#llm-provider) configures, at
  temperature 0.

Why jina: `prototypes/shortlist_recall.py` ranks a target library's whole surface
against 325 API pairs mined by PyMigBench and counts the true target in the top 10.

| Ranker | recall@10 | pairs with different names (229) |
|--------|-----------|----------------------------------|
| Pig (difflib on names, Hungarian matching on parameters) | 0.60 | 0.43 |
| bge-base-en-v1.5 (general text) | 0.64 | 0.51 |
| CodeRankEmbed | 0.66 | 0.53 |
| jina-embeddings-v2-base-code | 0.70 | 0.58 |
| Pig + jina (reciprocal rank fusion) | 0.66 | 0.52 |

`prototypes/mapping_agreement.py` then measures the whole mapping on those pairs, as
agreement with the API the developers used (like Pig's candidate evaluation), plus one
negative pair per library pair from another PyMigBench domain:

| Model | Pairs mapped as the developer did | API offered: picked it | When it picks, right | Negatives rejected |
|-------|-----------------------------------|------------------------|----------------------|--------------------|
| gemma4:31b-cloud | 134/271 (0.49) | 63/121 (0.52) | 63/78 (0.81) | 61/61 |
| gemini-3.8-flash | 151/271 (0.56) | 80/121 (0.66) | 80/89 (0.90) | 61/61 |

Pig's top-ranked API, with no LLM, is the developers' choice for 55 of the 121. The name
step agrees in 71 of 107 pairs. Agreement is a lower bound: developers sometimes chose
another API that also works (`bottle.static_file` -> `flask.send_file` instead of
`send_from_directory`).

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

