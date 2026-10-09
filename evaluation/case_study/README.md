# Case-study harness

This module runs the migration pipeline on a few real repositories, several times each, and saves
everything needed to explain what it cost and why it failed. It is the second evaluation next to the
TimeMachine-bench runner in `evaluation/`. The research design lives in `CASE_STUDY_PLAN.md` at the
repository root; this file explains the setting and how to operate the harness.

## 1. What this harness does

One subject is one repository plus one migration. The harness clones the repository, measures it,
runs the migration orchestrator `n` times with nothing changed between runs, and writes one folder
per run. A run folder holds the trace of every LLM and tool call, the diff, the manifest the agents
saw, the test result of every retry round, the harness's own final test run, two CodeQL passes and
the scores. A failed run is a data point, not a problem to fix.

## 2. The setting

**Difficulty is measured, not declared.** Two numbers define it:

```
files_total = production source files in the repository   (how big is the code base)
|R|         = call sites into the outgoing library         (how much code must change)
```

Both come from the untouched tree. `|R|` is the number of call sites CodeQL reports for the
prefixes named in the subject file, inside its `scope`, with no caps. A call site is one use of the
library, keyed by the line where it starts; a call spread over several lines counts once. Three
tiers; the higher tier wins when the two numbers disagree. The thresholds are frozen in `study.json`. File bounds are multiples of the
TimeMachine-bench median (14 files); the easy call-site bound is 40 (raised from 20 after the
candidate search, see `CASE_STUDY_PLAN.md` §3.1):

| Tier   | files_total | \|R\|     |
| ------ | ----------- | --------- |
| easy   | ≤ 70        | ≤ 40      |
| medium | 71 – 700    | 41 – 200  |
| hard   | > 700       | > 200     |

**Secondary label.** Each subject also carries `migration_kind`: `version_minimal` (runtime bump
only), `version_maximal` (runtime plus every dependency to its latest major) or `substitution`
(library replaced). It is reported as a covariate and drawn as the marker shape in the plots. It is
not an axis.

**Design.** One subject per tier is the target. Each subject runs 3 to 5 times. Held fixed for the
whole study: model, provider, per-agent temperature, prompts, retry cap, the orchestrator's budget
(LLM calls, fixer rounds), the agents' output and recursion limits, the retry-round early stop, manifest caps, snapshot of external lookups,
tier thresholds. The runner refuses to start when any of these differs from the
frozen `study.json`.

### The three subjects

Chosen on 2026-10-04. All three are Python. Each one is a different kind of migration: an HTTP
client swap, a cryptography API swap, and a web framework port. Sizes are measured with CodeQL
(`--measure-only`) on the base commit, inside each subject's `scope`.

| Tier   | Subject | Migration (replace → with)                       | files_total | \|R\| | files_in_R | Reference tests (untouched env)        | Baseline in the target env |
| ------ | ------- | ------------------------------------------------ | ----------- | ----- | ---------- | -------------------------------------- | -------------------------- |
| easy   | tweepy  | `requests`, `requests-oauthlib` → `httpx`, `oauthlib` | 45     | 28    | 6          | 169 passed, 3 skipped (5 s)            | collection fails: no `requests` |
| medium | certbot | pyOpenSSL `crypto` → `cryptography` (+ josepy 1 → 2) | 236    | 126   | 8          | 1,435 passed, 23 skipped (21 s)        | 48 failed, 180 errors       |
| hard   | ZenML   | FastAPI → `django`, `django-ninja`               | 1,717       | 1,049 | 50         | 266 passed, 10 skipped, 1 deselected (12 min) | green: FastAPI stays for the deployer |

**Where a run starts.** The pipeline runs after the developer has picked the replacement (in the
candidate-retrieval step) and changed the project's dependencies. Each subject's `setup.patch`
records that change: the dependency files are rewritten to the target SBOM before anything runs,
and the image installs that **target** environment. So the code is old but the environment is new,
and the old imports break, as in TimeMachine-bench. The bundle that goes and the bundle that
replaces it are hand-picked (`source_libraries`, `target_libraries`) and stated to the orchestrator;
choosing such bundles automatically is future work.

**Test count.** Because the baseline in the target environment can count no tests, "test count not
decreasing" is checked against `reference_tests`: the passed tests on the untouched environment.

Every image installs from the frozen PyPI proxy at the snapshot date 2026-10-01 and reinstalls the
mounted tree at test time, so a dependency the migration adds or bumps takes effect. certbot
additionally installs under its own constraints file, `tools/requirements.txt`, as its CI does.

**No per-agent limits, except a runaway guard.** The case study measures what the agents can do
in a realistic setting, so `run.py` lifts the recursion limits of all four agents out of reach
(`run.CASE_STUDY_PROFILE`). Their output caps (`FIXER_NUM_PREDICT`, `WEB_SEARCH_NUM_PREDICT`,
`PATCH_REVIEWER_NUM_PREDICT`) are raised from 4,096 to 32,768 tokens per call
(`run.RUNAWAY_OUTPUT_TOKENS`). At 4,096 Nemotron spent every call thinking and never wrote an edit.
Uncapped, one call in 317 looped in hidden reasoning up to the server's 65,536 tokens (8 minutes, empty
answer), while every other call stayed under 14,670; 32,768 never cuts real work and stops such a
loop in half the time. Each run stays bounded by the orchestrator's budget: at most 500 LLM calls
over all agents (`MAX_LLM_CALLS=500` in the profile; the benchmark keeps the 100 of `pipeline.toml`)
and 20 fixer rounds (`MAX_FIXER_ITERATIONS=20`; the benchmark keeps 5: on certbot a round covered about
one of eight files). The call cap is hard: the call that would exceed it stops the agent in the
middle of its round and the run ends `llm_budget`. The resulting limits are frozen in `study.json`
as `agent_limits` and `budget_limits`.

**Search engines.** The profile sets `WEB_SEARCH_BACKENDS=yahoo,duckduckgo` (asked one at a time
until one answers) and `WEB_SEARCH_MIN_INTERVAL_S=4`, because engines block a host that sends a
burst of queries. The list is checked against the engines the installed ddgs offers: ddgs 9.16
dropped Bing and Yandex, and for an unknown name it only logs a warning and searches "auto"
(Wikipedia and Grokipedia first, then engines at random). Earlier runs configured with
`yandex,bing,...` searched that way without notice. From this host Yahoo answered 5 of 5 test
queries, DuckDuckGo 1 of 5, and Brave, Google, Mojeek and Startpage none. Yahoo also refuses queries in bursts, so
`WEB_SEARCH_RETRY_AFTER_S=20` asks every engine once more after a pause when all failed, and
`LOOKUP_TIMEOUT_SECONDS=90` leaves room for that second pass.

**Reasoning, chosen per run.** `--reasoning on|off|default` sets `LLM_REASONING` and is recorded in
`study.json` as `llm_reasoning`. It is not part of the fixed profile because the right choice depends
on the model. Nemotron reasons before every answer; unless the client keeps that reasoning (`on`),
each call of the fixer's loop started without its plan and re-read the same lines, so Nemotron runs
use `--reasoning on`. With reasoning on, Gemini 2.5 Flash-Lite sent malformed tool calls
(`MALFORMED_FUNCTION_CALL`, 5 of 16 calls; 0 of 16 without), so Gemini runs use `default`. Kept
reasoning is saved in `messages/<call_id>.json` as `reasoning`; on OpenRouter the pipeline uses
`ChatOpenRouter` (`langchain-openrouter`) for it.

**Timeouts and retries.** The profile sets `LLM_TIMEOUT=600`: the 180 s of `pipeline.toml` cut
off a certbot fixer call, and with long reasoning and up to 32k output tokens a call can take 4-5
minutes. Every agent retries a model call that fails on the provider's side twice
(`utils.agent_middleware.TransientModelRetry`) and then ends its loop with an error message, so a
fixer round keeps its staged edits.

`study.json` records the whole profile as `environment_profile`, held fixed like the other fields.

**Model for testing the setup.** `pipeline.toml` defaults to Nemotron 3 Super (`nemotron-3-super:cloud`
on Ollama cloud; `nvidia/nemotron-3-super-120b-a12b:free` on OpenRouter), free on both and able to
call tools. It is used to test and debug the setup; the model of the final evaluation is not chosen
yet. Keep all repetitions of a subject on one provider: `run.json` records `provider`.

#### easy: tweepy, `requests` → `httpx`

**What it is.** [tweepy](https://github.com/tweepy/tweepy) is the most used Python client for
the X (Twitter) API, MIT, about 11k stars. It has three synchronous clients: `API` (v1.1),
`Client` (v2) and `StreamingClient`. All three send their HTTP requests through `requests`. Login
goes through `requests-oauthlib` (OAuth 1 and OAuth 2). The `asynchronous/` package already uses
`aiohttp` and is out of scope.

**The migration.** Replace `requests` and `requests-oauthlib` with `httpx` and `oauthlib` in
`tweepy/`. `oauthlib` is already a dependency and does the OAuth work; `requests-oauthlib` was only
the glue to `requests`. The SBOM pair records this: in the source `oauthlib` is reached only through
`requests-oauthlib`, in the target tweepy depends on it directly, so the diff lists it as `promoted`
and the agents are told to use it. The async client (`tweepy/asynchronous/`) already signs requests with
`oauthlib.oauth1.Client.sign` and sends them with aiohttp, which is the pattern to follow. Base commit `c1978d6` (2026-07-02). Upstream
never did this migration.

**Tests.** 173 tests. They replay recorded HTTP traffic with vcrpy (`record_mode='none'`), so they
run offline and do exercise the HTTP code. No test imports `requests`.

**Threats.**

- **The recorded traffic may not replay.** The recordings were made through `requests`. Checked on
  2026-10-04: the same recorded GET, POST and gzip responses replay through httpx as through
  `requests` (vcrpy 8.3, `record_mode='none'`). Not checked: media upload and streaming recordings.
- **OAuth has no drop-in replacement.** `requests-oauthlib`'s `OAuth1Session`, `OAuth2Session` and
  `OAuth1` are built on `requests`. The agent must rebuild them on `oauthlib` and httpx;
  `OAuth2UserHandler` even inherits from `OAuth2Session`. `requests_oauthlib` is part of `R`, so a run
  that leaves it in place is incomplete.
- **`requests` is part of the public API.** `Client.session` is a `requests.Session` and
  `return_type=requests.Response` is documented. Code that uses tweepy depends on these types. The
  migration breaks that contract, and the tests cannot show it.
- **Streaming reconnect is weakly tested.** `StreamingClient` reads lines and reconnects on
  `requests.ConnectionError` and `ChunkedEncodingError`. httpx has other exception classes and
  another streaming API. A wrong mapping only shows up on a dropped connection, which no recording
  contains.
- **Docstrings mention `requests`.** 63 grep hits are docstring types. CodeQL counts code only, so
  stale documentation is not measured.

#### medium: certbot, pyOpenSSL `crypto` → `cryptography`

**What it is.** [certbot](https://github.com/certbot/certbot) is the EFF client that gets and
renews Let's Encrypt TLS certificates, Apache-2.0, about 33k stars. It is a monorepo: the `acme`
protocol library, the `certbot` client, and plugins for web servers and DNS providers.

**The migration.** Replace `OpenSSL.crypto` (certificates, keys, CSRs) with `cryptography.x509` and
`cryptography.hazmat`. The pyOpenSSL maintainers deprecated that module. Scope: `acme`, `certbot`
and `certbot-nginx`. `OpenSSL.SSL` (TLS connections, used by the `tls-alpn-01` server in
`acme/standalone.py`) is not deprecated and stays. Base commit `725c64d` = v2.9.0 (2024-02-08), just
before upstream started the same migration.

**Tests.** About 1,448 unit tests, offline (network is mocked). The integration tests in
`certbot-ci` need a Pebble ACME server and are not used. 7 test files build their inputs with
`OpenSSL.crypto`.

**Threats.**

- **The boundary runs inside one library.** `OpenSSL.SSL` stays and `OpenSSL.crypto` goes. But `SSL`
  calls take `crypto` objects (for example `use_certificate`). At those points the code must convert
  between the two worlds. `R` must use the prefix `OpenSSL.crypto` exactly, or it would count the
  `SSL` sites that must stay.
- **A second library has to move too.** `josepy` 1.x wraps pyOpenSSL certificates in
  `ComparableX509`. josepy 2 removed it. So the migration also needs a version bump of `josepy` and
  changes in `acme.messages`. This mixes a substitution with a version upgrade.
- **The public API changes.** `acme.crypto_util` takes and returns pyOpenSSL objects. The Apache and
  DNS plugins, and third-party plugins, call it. Those packages are out of scope, so their breakage
  is not tested.
- **Wrong code here is a security problem.** Certificates, keys and CSRs can differ in small ways
  (encoding, extension order, SAN parsing, default key size) and still pass the tests. Every passing
  run gets a manual review of these points.
- **The tests compare objects.** Tests that build pyOpenSSL fixtures still run (pyOpenSSL stays
  installed for `SSL`). But an assertion that compares a returned object with a pyOpenSSL object fails
  once the code returns `cryptography` objects. Those tests need harness changes under the
  assertion-preserving rule.
- **Contamination is likely.** Upstream did this migration in several PRs during 2024–2025 (#9909,
  #10111, #10245, released in 5.0.0). Models trained after that may have seen it. The upstream diffs
  are kept as a reference for the manual review, and the model cutoff is recorded.

#### hard: ZenML, FastAPI → Django-ninja

**What it is.** [ZenML](https://github.com/zenml-io/zenml) is an open-source MLOps framework,
Apache-2.0, about 5.6k stars. The ZenML server is a REST API that stores pipelines, runs, artifacts,
stacks, users and secrets. The CLI, the Python SDK and the web dashboard all talk to it.

**The migration.** Port the server's web layer in `src/zenml/zen_server/` (1,049 call sites in 50
files, 35 router modules, 284 routes) from FastAPI to Django-ninja. Django-ninja is built on Pydantic like FastAPI,
so the request and response models in `zenml.models` stay. The database layer (SQLModel in
`SqlZenStore`) stays. `src/zenml/deployers/server/` also uses FastAPI, but it is a separate feature
(serving pipelines) and is out of scope. Base commit `cc064f1` (2026-09-15). Upstream never did this
migration.

**Tests.** The oracle is `tests/integration/functional/test_zen_server_api.py` plus
`zen_stores/`: 267 tests that drive a local ZenML server (a daemon on sqlite) through ZenML's own
`RestZenStore`, which sends plain HTTP with `requests`. They do not depend on the framework. One
run takes about 12 minutes. On the base commit 266 pass, 10 are skipped, and
`test_name_uniqueness_checks_on_stack_crud` fails; it is deselected.

**Setup patch** (`zenml/setup.patch`, applied before anything runs and recorded):

- The local daemon hard-codes "no authentication", so every request is an admin and the 28 login,
  API-key and permission tests cannot pass. The patch lets the daemon honour
  `ZENML_SERVER_AUTH_SCHEME` (default unchanged), and the image sets password auth. The test
  harness's local deployment gets the default credentials, as its docker deployments already have.
- The 26 instruction files for coding agents (`AGENTS.md`, `CLAUDE.md`, `.agents/`, `.claude/`,
  `.cursor/`) are removed. The rule is the same for every subject; only ZenML has such files.

**Threats.**

- **Too big for one prompt.** About 904 sites. The manifest caps are 1,500 rows in total and 100 per
  file. Some router files may hit the per-file cap. The measurement checks this, and the caps are
  set before the freeze. Cost per run will be much higher than for the other subjects.
- **Auth and permissions can disappear quietly.** 276 `Security(...)` and `Depends(...)` calls
  carry authentication, RBAC and paging. Django-ninja handles auth differently. A port that drops a
  permission check may still pass, because the tests mostly log in as an admin. Every passing run
  gets a manual review of auth on a sample of routes.
- **The HTTP contract is wider than the tests.** The dashboard and old clients rely on paths, query
  parameter names, status codes, the shape of error JSON and the OpenAPI schema. FastAPI and
  Django-ninja format validation errors differently. Filter models are bound to `fastapi.Query`
  (`zenml/models/v2/base/filter.py`). The tests cover the SDK's calls, not every client.
- **Much of the work is not routes.** The uvicorn daemon launcher (`zen_server/deploy`), the
  middleware (CSRF, rate limit, secure headers, OpenTelemetry), streaming responses and startup
  hooks all need a Django or ASGI equivalent.
- **FastAPI stays installed.** The out-of-scope deployer still needs it. So completeness is measured
  inside `zen_server/` only, and the SBOM security delta of this subject says little.
- **The repository instructs coding agents.** `zen_server/AGENTS.md` and `.agents/skills/` tell
  coding agents how to write FastAPI code. If the pipeline read them, they would work against the
  migration. The setup patch removes them.
- **The auth oracle depends on the setup patch.** The patched daemon code is inside the migration
  scope. A port that drops the `ZENML_SERVER_AUTH_SCHEME` handling turns auth off, and the 28 auth
  tests then fail. That is the intended signal, but it means the agent must keep a line that came
  from the study, not from upstream.
- **The tests are slow, and the oracle is a subset.** One test run takes about 12 minutes, so a
  run with five retries takes more than an hour. Only the server-facing integration tests are used,
  not the pipeline-execution suites. That choice is part of the oracle and is reported.

#### Threats shared by all three

- **One language.** All subjects are Python, so the case study supports no claim about Java.
- **Grep is not CodeQL.** The table above is approximate. The study reports the CodeQL numbers.
- **The tests are the projects' own.** They were not written to judge a migration. Where they are
  weak (OAuth, streaming, auth checks, certificate details) the passing-run review is the check.
- **Scope is narrower than the repository.** certbot and ZenML migrate only part of the repo. The
  harness must limit `R` and the residual check to the in-scope paths. The subject file needs a
  `scope` field for that.

## 3. What is measured

| Group | Metrics | Defined in |
| ----- | ------- | ---------- |
| Success | tests pass; migration complete (no residual reference, or old version gone); test count not decreasing; `landed` = all three | `CASE_STUDY_PLAN.md` §5A |
| Localisation | call-site recall `|A ∩ R| / |R|`, file recall, missed sites, off-target edits | §4.3 |
| Retrieval | manifest recall against the uncapped `R` | §4.3, §4.4 |
| Completeness | residual references: CodeQL hits on the migrated tree | §4.3 |
| Cost | tokens in / out / cached / reasoning per call, per agent, per fixer round; wall time per graph node and per orchestrator tool; USD from `prices.toml` | §7 |
| Retry behaviour | fixer rounds, termination reason, test result of every round | §5C, RQ4 |
| Security | vuln count, CVSS sum, EPSS sum, KEV hits, component count for source and twin; introduced, eliminated, shared; realised gain gated on `landed` | §6 |
| Attribution | manifest / migrator / incomplete_weak_suite / suite_misses_sites / none | §4.4 |

## 4. How a run works

```
subject  = load(subjects/<id>.toml)
source   = clone(subject.repo_url, subject.base_commit); apply(subject.build.setup_patches)
R_pre    = codeql(source, subject.ecosystem, subject.migration.outgoing)      # uncapped
tier     = assign_tier(files_total(source), |R_pre|, study.tier_thresholds)

for rep in 1..n:
    target = copy(source); git commit                                        # diff base
    image  = docker build(subject.build.dockerfile)                          # if any
    freeze web_search and fetch_changelog behind the snapshot store
    spec   = MigrationSpec(ecosystem, sbom_diff, scan_prefixes=outgoing, scan_paths=scope,
                           test_command       = full suite,                 # baseline
                           round_test_command = full suite, CASE_STUDY_MAXFAIL=25)   # retry rounds
    outcome = run_pipeline(spec, callbacks=[trace], on_update=save_state_update)
    oracle  = run full suite on target                                       # the harness, not the pipeline
    R_post = codeql(target, ...)                                            # residual references
    sboms  = trivy(source), trivy(target)                                    # if trivy is installed
    outcome.json = score(R_pre, R_post, agent.diff, manifest, baseline, oracle, sboms)
    run.json     = identity, timestamps, termination_reason, fixer rounds, budget used
```

**Tracing.** Nothing in the pipeline knows it is being traced. `run_pipeline` hands the trace
handler to the orchestrator node, which adds it to the callback list it passes to every subagent.
Each LLM or tool call is attributed to the agent that made it (`lc_agent_name`:
`migration_orchestrator`, `web-search-agent`, `fixer-agent`, `patch-reviewer-agent`); `iteration`
counts the orchestrator's `run_fixer` calls. The test result that `run_patch_reviewer` returns after
an approved patch is recorded as a `test_round` record. The pipeline also reports the whole output of that test run as a
LangChain custom event (`TEST_RUN_EVENT`); the trace handler writes it to `test_round<k>.txt`.

**Who decides "tests pass".** The pipeline's own last test run may be shortened (see below) and is
the pipeline's claim. After the pipeline stops, the harness runs the full suite once more on the
migrated tree. Only this oracle run counts as "tests pass" in the scores. `run.json` keeps the
pipeline's claim as `pipeline_tests_passed`, so the two can be compared.

**Early stop in retry rounds.** Retry rounds run the suite with `CASE_STUDY_MAXFAIL=25`; each subject
image passes it to pytest as `--maxfail`. A broken round then stops after 25 failures instead of
running everything. The baseline and the oracle run leave it unset. The value is frozen in
`study.json` (`round_maxfail`; `--round-maxfail 0` turns it off). Parallel test runs are used where
the suite allows it: certbot runs with 4 workers. ZenML stays serial: under 4 workers a different
test failed in each of 3 baseline runs, because its tests share logins and global listings on one
server.

## 5. How to add a subject

Create `subjects/<id>.toml`. Paths are relative to the subject file.

```toml
id = "cs1"                          # lowercase; used in result paths
repo_url = "https://github.com/acme/app"
base_commit = "…"                   # full SHA
ecosystem = "maven"                 # "pypi" | "maven": CodeQL pack, test-path rule, source suffix

[migration]
migration_type = "version"          # what the pipeline receives: "version" | "substitution"
migration_kind = "version_minimal"  # secondary label: version_minimal | version_maximal | substitution
outgoing = ["javax.servlet"]        # CodeQL prefixes that define R: import roots (pypi) or package prefixes (maven);
                                    #   a dotted pypi entry (OpenSSL.crypto) keeps only that subtree of its root
scope = []                          # repo-relative dirs the migration covers; R and residuals count only there; [] = all
sbom_source = "cs1/sbom_source.json"   # CycloneDX; SBOMDiff.compute(source, target) is the migration
sbom_target = "cs1/sbom_target.json"
source_libraries = []               # substitution only: the bundle that goes, e.g. ["requests", "requests-oauthlib"]
target_libraries = []               # substitution only: the hand-picked replacement bundle, e.g. ["httpx", "oauthlib"]
target_cve = ""                     # the advisory that motivated the migration, if any

[context]                           # covariates for the write-up; the pipeline never reads them
stars = 2
archived = true
license = "Apache-2.0"
real_migration_commit = ""          # empty if the project never did this migration itself
real_migration_date = ""

[build]
dockerfile = "cs1/Dockerfile"       # optional; the build context is the checkout's parent
workdir = "/app"                    # where the checkout is mounted inside the image
test_command = "mvn -q -o verify"   # run inside the image; empty = the image's CMD runs the tests
test_timeout_s = 900                # generous: a timeout is an infrastructure failure, rerun it
network = "bridge"                  # docker network of the test container; "host" reaches the PyPI proxy on localhost
reference_tests = 169               # passed tests on the untouched environment; the run must not end with fewer
setup_patches = []                  # applied with git apply -p0 before anything runs
```

The checkout directory is named `<owner>__<repo>`, so a Dockerfile can `COPY acme__app /app`
exactly as the TimeMachine-bench images do.

To turn a TimeMachine-bench task into a subject (the leftmost point of every cost curve):

```bash
uv run python -m evaluation.case_study.benchmark_point --repo owner/name --id bench_point
```

## 6. How to run

Measure a subject and see its tier, without running the pipeline:

```bash
uv run python -m evaluation.case_study.run --study s1 --subject cs1 --measure-only
```

Run one subject for three repetitions (the first call freezes `study.json`):

```bash
uv run python -m evaluation.case_study.run --study s1 --subject cs1 --reps 3
```

Resume from repetition 4, or redo a repetition after an infrastructure failure (the reason is
written to the journal):

```bash
uv run python -m evaluation.case_study.run --study s1 --subject cs1 --start-rep 4 --reps 2
```

```bash
uv run python -m evaluation.case_study.run --study s1 --subject cs1 --reps 1 --start-rep 2 --rerun "docker daemon restarted"
```

Tables and figures:

```bash
uv run python -m evaluation.case_study.analysis --study evaluation/results/case_study/s1
```

Options worth knowing: `--snapshot-mode record|replay|live` (record during the pilot, replay
during the study), `--max-retries`, `--model-cutoff YYYY-MM` (recorded for the contamination
argument), the four `--files-*-max` / `--r-*-max` tier thresholds, and `--allow-dirty` to run with
uncommitted pipeline changes (recorded in `study.json`).

## 7. The run folder

```
evaluation/results/case_study/<study>/
  study.json                 frozen configuration: git sha, model, provider, temperatures, caps,
                             snapshot id, prompt hashes, subject hashes, tier thresholds
  journal.jsonl              one line per event: measured, run_started, run_finished, rerun, …
  prices.toml                per-million token prices per served model, with the date (you write it)
  labels.jsonl               failure codebook labels and passing-run checks (you write it)
  runs.csv  llm_calls.csv  summary.json  figures/     written by the analysis
  <subject>/rep<k>/
    run.json                 run_id, subject, rep, tier, migration_kind, model, timestamps,
                             wall_time_s, iterations (fixer rounds), test_rounds, termination_reason,
                             abort_reason, budget_exceeded, llm_calls, pipeline_tests_passed,
                             oracle_wall_time_s, oracle_timed_out, error
    trace.jsonl              llm_call / tool_call / node_span / test_round records
    messages/<call_id>.json  prompt (with tool calls and tool call ids, so it replays), response,
                             reasoning and tool calls of every LLM call, secrets redacted
    state_updates.jsonl      the two graph node updates (baseline_tests, deep_orchestrator)
    baseline_tests.txt       test output before migration (the pipeline keeps the tail)
    test_round<k>.txt        full test output of the k-th retry round (the agents get a short tail)
    final_tests.txt          full output of the harness's oracle run
    manifest.json            what the code reviewer showed the agents, repo-relative
    agent.diff               git diff HEAD of the migrated tree
    R_pre.csv  R_post.csv    CodeQL rows before and after; R_post = residual references CodeQL can see
    R_dangling.csv           uses left under a removed import (Python); residual = R_post + R_dangling
    sbom_source.json  sbom_twin.json   Trivy CycloneDX SBOMs of both trees (when trivy is installed)
    outcome.json             scores of §3 plus the security delta
    error.txt                traceback, only when the harness or pipeline raised
```

`termination_reason` is one of `success`, `pipeline_abort` (the orchestrator stopped on its own),
`max_retries` (fixer budget used up), `llm_budget` (LLM-call budget used up), `recursion_limit`,
`test_timeout`, `llm_timeout`, `llm_unavailable` (the model provider kept failing or refused the call,
e.g. a used-up quota), `harness_error`, `infra_fail`. The first five are pipeline outcomes.
The last five are infrastructure and are rerun. An `oracle_timeout` in the journal means the
harness's final test run hit `test_timeout_s`; it is also infrastructure and is rerun.

## 8. Operating rules

- **No reprompting, no hints, no manual edits during a measured run.** The pipeline's own retry
  loop is the only retry. A run that stopped early is scored as it stands: recall shows how far it
  got, residual references show what is left.
- **Nothing changes after the freeze.** Prompts, caps, model, retry cap, snapshot. If a change is
  unavoidable, start a new study id and rerun every cell.
- **Infrastructure failures are rerun, pipeline failures are not.** Infrastructure means Docker or
  network errors, a harness bug, a host timeout. "The pipeline did not manage to migrate" is never
  infrastructure. Every rerun goes through `--rerun REASON`, which writes the journal line.
- **Label after all runs are done.** Failed runs get one label from the codebook fixed in
  `CASE_STUDY_PLAN.md` §5C.1 plus a pointer to the evidence file. Passing runs get the two-field
  check (residual references zero? real migration, yes/no and why). One annotator; stated as a
  threat.
- **Assisted continuation is a separate phase.** One failed run per subject, at most three hints
  from the fixed menu, logged under `assisted/`, never a point on the cost curves.

## 9. Reproducing the figures

```bash
uv run python -m evaluation.case_study.analysis --study evaluation/results/case_study/s1
```

| Figure | Drawn from |
| ------ | ---------- |
| P1 cost vs \|R\| | `runs.csv`: `r_size`, `tokens_total`, `wall_time_s` |
| P2 cost vs files | `runs.csv`: `files_total`, `files_in_r`, `tokens_total` |
| P3 cost vs tier | `runs.csv`: `tier`, `tokens_total`, `wall_time_s`; median bar per tier |
| P4 tokens per node | `runs.csv`: `tokens_by_node` (from `trace.jsonl`) |
| P5 iterations vs tier | `runs.csv`: `tier`, `iterations` |
| P6 tokens per call site | `runs.csv`: `tokens_total / r_size` |
| P7 manifest recall vs \|R\| | `runs.csv`: `r_size`, `manifest_recall` |
| P8 success vs tier | `summary.json`: pass@1 with Wilson interval, tests-pass and landed side by side |

`summary.json` also holds, per subject, pass@k and pass^k estimated from `p = c / n` (with `n`
runs and `c` successes the exact forms collapse to 0 or 1), the median tokens, wall time, cost and
iterations, and the attribution counts.

## Module layout

| File | Responsibility |
| ---- | -------------- |
| `subject.py` | `Subject` model and TOML loader; `SubjectMeasurement`, `TierThresholds`, `assign_tier` |
| `study.py` | `StudyConfig`, `freeze_or_verify`, prompt and file hashes, git state, `Journal` |
| `trace.py` | `TraceRecorder` and `TraceCallbackHandler` (LangChain callbacks → `trace.jsonl`, `messages/`) |
| `measure.py` | uncapped CodeQL pass, source-file count, CSV round trip for usage rows |
| `scoring.py` | set algebra on `R` and `A`, test-count parsing, completeness, attribution, `score_run` |
| `security.py` | `RiskScorer` over OSV / EPSS / KEV, `security_delta`, Trivy SBOM generation |
| `runner.py` | `CaseStudyRunner`: checkout, image, spec, pipeline with trace, oracle run, artifacts, `termination_reason` |
| `run.py` | CLI; builds and verifies the study configuration |
| `analysis.py` | pass@1, pass@k, pass^k, Wilson; `runs.csv`, `llm_calls.csv`, `summary.json`, figures |
| `benchmark_point.py` | one TimeMachine-bench task → subject file with SBOMs, Dockerfile and setup patches |

Pipeline features the harness relies on: `MigrationSpec.ecosystem`, `test_timeout_s`,
`scan_prefixes`, `scan_paths` (the subject's scope) and `round_test_command`;
`utils.code_retrieval.PrefixSelector`, used by both the pipeline's CodeQL step and `measure.py`, so the
agents are shown the same `R` the run is scored against; `main.run_pipeline(callbacks=, on_update=)`
with the callbacks forwarded to every subagent (`configurable.study_callbacks`); the agent
temperatures as named constants (`ORCHESTRATOR_TEMPERATURE`, `FIXER_TEMPERATURE`,
`WEB_SEARCH_TEMPERATURE`, `PATCH_REVIEWER_TEMPERATURE`) recorded in `study.json` together with the
orchestrator's `[budget]` caps; `utils/source_paths.py`; `tools.knowledge.configure` and
`tools.search_backend.RecordedSearchBackend` for frozen lookups.
