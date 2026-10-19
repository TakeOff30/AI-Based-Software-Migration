# Case-study harness

This module runs the migration pipeline on one real repository, several times, and saves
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
prefixes named in the subject file, inside its `scope`, with no caps, on files git lists in the
checkout. The git check is case-sensitive: on macOS CodeQL also extracts files under case variants of
their real path (anomalib's `models/image/Ganomaly/` next to `ganomaly/`), which raised anomalib's
`|R|` from 1116 to 1546. A call site is one use of the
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

**Design.** One subject (since 2026-10-10; the first design had one per tier). It runs 5 times.
The tier is still measured and recorded, for comparison with the benchmark point only. Held fixed for the
whole study: model, provider, per-agent temperature, prompts, retry cap, the orchestrator's budget
(LLM calls, fixer rounds), the agents' output and recursion limits, the retry-round early stop, manifest caps, snapshot of external lookups,
tier thresholds. The runner refuses to start when any of these differs from the
frozen `study.json`.

### The subject: nanobot, litellm → openai + anthropic

| Subject | Migration (replace → with) | files_total | \|R\| | files_in_R | Reference tests (untouched env) | Baseline in the target env |
| ------- | -------------------------- | ----------- | ----- | ---------- | ------------------------------- | -------------------------- |
| nanobot | `litellm` → `openai`, `anthropic` | 74   | 26    | 3          | 595 passed, 1 deselected (14 s) | collection fails: no `litellm` |

**What it is.** [nanobot](https://github.com/HKUDS/nanobot) is a personal AI assistant framework,
MIT, about 49k stars. It talks to chat channels (Telegram, Slack, Matrix and others) and sends every
model call through one provider class. Before the migration that class was `LiteLLMProvider`, built
on `litellm.acompletion`.

**Why this migration.** On 2026-03-24 litellm 1.82.7 and 1.82.8 were published with a credential
stealer (GHSA-5mg7-485q-xm76). nanobot pinned `litellm<=1.82.6` that day (`38ce054`, the base
commit), and the next upstream commit (`3dfdab704e`) replaced litellm with the official SDKs. That
commit is the human reference. The pinned 1.82.6 is not itself trojanised, so the subject has no
`target_cve`; OSV lists 33 advisories on it, all in the litellm proxy server, which nanobot does not
run.

**The migration.** In `nanobot/`, remove every use of litellm: `providers/litellm_provider.py`
(the provider: completion, streaming, response parsing), `cli/models.py` (context-window and
model-name lookups through `litellm.model_cost`) and one call in `cli/commands.py`. `openai` is
already a dependency (`custom_provider.py` uses `AsyncOpenAI`); `anthropic` is added by the setup
patch at the snapshot's 1.11.0. The scope excludes `bridge/` and `tests/`.

**Tests.** 596 unit tests, offline, 14 s. One Matrix test fails on the untouched tree because the
snapshot's `nh3` strips `mxc://` image sources; the image deselects it. Six test files import
litellm or `LiteLLMProvider` (`test_litellm_kwargs.py` patches `litellm.acompletion`), so the
subject sets `test_edit_policy = "harness_only"`: the pipeline may migrate test setup, and reverts
any edit to test names, asserts, expected values or skips.

**Threats.**

- **The provider registry is built on litellm's model prefixes.** `providers/registry.py` maps
  providers through `litellm_prefix` strings. CodeQL sees no litellm use there, so they are not in
  `R`, but upstream rewrote that file. A run can pass while leaving dead routing behind.
- **Cost and context-window data has no counterpart.** `litellm.model_cost` gives prices and token
  limits per model. Neither SDK has it. Upstream deleted most of `cli/models.py` (−206 lines);
  the tests cover only part of that behaviour.
- **The tests mock the old library.** `test_litellm_kwargs.py` asserts on the keyword arguments
  passed to `litellm.acompletion`. After the migration those tests must mock the new client while
  keeping their asserts, which the harness-only rule allows only for setup code.
- **Contamination.** The upstream migration is public since 2026-03-24; the model cutoff is
  recorded and the diff is compared with `3dfdab704e`.
- **The replacement was hand-picked.** Candidate retrieval ranked only litellm upgrades; its gate
  dropped `openai` and `anthropic` (API coverage 0.00). See `CASE_STUDY_PLAN.md` §3.4.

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
mounted tree at test time, so a dependency the migration adds or bumps takes effect.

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

**Fixer rounds have a call cap, a review reserve and a no-progress stop.** The first dspy run spent
~120 calls per fixer round and started its fifth round with 47 of 500 calls left; the round ended
with nothing to review. Now each fixer round may make at most `FIXER_ROUND_MAX_CALLS=60` model calls,
less when the budget is lower; at the cap the fixer is asked for its edits (6 calls are held back for
that turn). `run_fixer` is refused once only the reserve is left: the dearest patch review so far
(else `REVIEWER_ESTIMATE_CALLS=15`) plus `LLM_RESERVE_MARGIN_CALLS=10`. The run stops as
`no_progress` after `NO_PROGRESS_ROUNDS=3` test rounds in a row without progress (a new best of oracle passes, then suite passes at that oracle count) (the
baseline counts as the start). The orchestrator sees all of it as `budget` in its first message,
in `read_blackboard_status` and in every fixer and review result.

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

### Candidate v2 subjects: dspy (litellm → any-llm-sdk) and PraisonAI (litellm → openai) (T1b, cs/T1b)

Two more subjects move off litellm after the 2026-03-24 compromise (litellm 1.82.7/1.82.8 shipped a
credential stealer, GHSA-5mg7-485q-xm76). Both repositories' ranges accepted those releases that day;
the releases are deleted, so the images install 1.82.6. How they were found and why: 
`notes/repo_search_supply_chain.md`.

| Subject | Base commit | Scope | files_total | \|R\| | files_in_R | Reference tests (untouched env) | Baseline in the target env |
| ------- | ----------- | ----- | ----------- | ----- | ---------- | ------------------------------- | -------------------------- |
| dspy | `a3874e34` (2026-03-23, parent of the litellm pin) | `dspy` | 141 | 29 | 11 | 734 passed, 47 deselected | collection fails: `import litellm` in a test helper |
| praisonai | `dbcd36ed` (2026-03-26, parent of the litellm cap) | `src/praisonai-agents/praisonaiagents/llm/llm.py` | 1846 | 88 | 1 | 5154 passed, 650 deselected | 136 failed (litellm is imported lazily) |

**The oracle is added, not found.** Both projects' own tests reach the litellm call sites only by
patching litellm (dspy: 9 of 29 sites by litellm-free tests; PraisonAI: 0 of 88), so a test that
patches the old library cannot judge the new one. The first setup patch of each subject,
`<id>/oracle_tests.patch`, adds `tests/oracle/`: a local OpenAI-compatible HTTP server
(`fake_provider.py`) and tests that assert only on the reply the caller gets and the request the
provider receives. Any client that speaks the OpenAI HTTP API passes them, before and after the
migration. Coverage of R by passing litellm-free tests: dspy 29 of 29, PraisonAI 78 of 88 (the other
10 cannot run at the base commit; two of them sit behind PraisonAI bugs). Breaking each site in turn is
caught for 31 of 33 (dspy) and 72 of 86 (PraisonAI) mutants. Tooling: `notes/supply_chain/coverage/`.

**The images.** Dependencies come from the PyPI time machine at the base-commit date
(`/snapshot/2026-03-23`, `/snapshot/2026-03-26`), not the shared 2026-10-01. Tests run offline: a dead
proxy for outbound traffic, loopback exempt for the fake provider. Tests that fail on the untouched
tree are listed in the Dockerfile and dropped by a small pytest plugin, because `--deselect` matches
node-id prefixes (`test_x` also drops `test_x_async`); a listed path without `::` skips a file that
fails to import. dspy needs `libsndfile1` (soundfile); PraisonAI replaces its `pytest.ini` addopts
(a thread timeout aborts the whole run; a signal timeout fails one test).

**The migration.** `<id>/setup.patch` is the developer's dependency change. dspy: litellm is
replaced by `any-llm-sdk>=1.12.1` in the runtime dependencies and removed from the dev extra; the
user picked any-llm-sdk over `openai` because it keeps multi-provider routing (scored by hand in
`notes/repo_search_supply_chain.md` §7.1; retrieval never generated it). 1.12.1 is the newest release
in the base-date snapshot (1.13.0 came out later on 2026-03-23). PraisonAI: litellm is removed from
the `llm` and `memory` extras, and the target is `openai`, already a dependency (pending the user's
pick). SBOMs: dspy 66 → 37 packages (any-llm-sdk and openresponses-types added; aiohttp and 29 others
leave with litellm), PraisonAI 95 → 89.

**A trap in any-llm 1.12.1.** It raises `any_llm.ContextLengthExceededError` for OpenAI's
`context_length_exceeded` 400 only when `ANY_LLM_UNIFIED_EXCEPTIONS=1` is set; otherwise the raw
`openai.BadRequestError` comes through. dspy's ReAct truncation and the chat adapter depend on
recognising that error; the oracle tests check the behaviour, not the exception type.

**Smoke runs (2026-10-17, cs/T2 harness, gemini-3.8-flash).** S1 (pipeline, 30 calls) and S2 (Gemini
CLI, 10 turns, canary `AGENTS.md`) passed every check of `smoke_check.py` on both subjects. All four
stopped on their cap before editing code; the pipeline's manifest recall was 1.0 (dspy) and 0.94
(PraisonAI).

### Candidate v2 subject: dolphinscheduler, fastjson → Gson (T1c, cs/T1c)

Apache DolphinScheduler moved off fastjson to Jackson by hand in 2020 (#2850, #2960). The case study
migrates it to Gson instead, candidate retrieval's pick (below). The base is the parent of #2850, on
fastjson 1.2.61, which CVE-2022-25845 covers (untrusted data deserialized past the
AutoType block). It is reachable over HTTP: `DataSourceController.java:100` hands the `other` request
parameter to `JSON.parseObject` at `DataSourceService.java:529`. How it was found and measured:
`notes/repo_search_tpl_v3.md` §5.

| Subject | Base commit | Scope | files_total | \|R\| | files_in_R | Reference tests (untouched env) | Baseline in the target env |
| ------- | ----------- | ----- | ----------- | ----- | ---------- | ------------------------------- | -------------------------- |
| dolphinscheduler | `c8ab27ac` (2020-05-31, parent of #2850) | common, api, alert, dao, remote, service | 480 | 113 | 16 | 331 run: 330 passed, 1 skipped; 16 test files reference fastjson | compilation fails: `package com.alibaba.fastjson does not exist` |

**Scope.** `common` and `api` hold the HTTP-reachable parses and the `JSONUtils` wrapper; `alert`,
`dao`, `remote` and `service` are the modules `api` is built on and stop compiling once fastjson is
gone. The server modules (about 80 more call sites) are not built.

**The oracle.** The project's own tests run 11% of the call sites without importing fastjson.
`dolphinscheduler/oracle/` is a Maven project of 44 tests (Mockito/PowerMock, no Spring context, no
services): 42 run all 113 call sites and compare JSON by structure with Jackson; `EnvironmentGuardOracleTest`
fails while any fastjson class can be loaded (a pom that brings it back, a shaded jar, classes copied
into the tree) and while Gson is missing. The oracle's asserts use Jackson only to compare JSON, so they
hold for any target. On the developers' own Jackson migration (`11c4c5832`) 41 of 44 pass; the 3
failures are two behaviour changes in that migration (notes §5.3).

**The image.** `maven:3.9.9-eclipse-temurin-8` plus PostgreSQL (with DolphinScheduler's schema) and
ZooKeeper 3.5.10, which `run_suite.sh` starts; PostgreSQL runs as `postgres` when the runner is root.
The base commit is fetched from GitHub by its id and its dependencies pre-fetched into `/opt/m2`; its
own module jars are then dropped, so the oracle can only run against what `install.sh` built from the
tree under test. `install.sh` builds the six modules without test sources; `run_suite.sh` runs the
`common` and `api` tests (about 6 minutes) and prints one summed `Tests run:` line. `HttpUtilsTest`
(fetches github.com) and `OSUtilsTest` (needs host metrics and sudo) are excluded. Maven Central
blocked this host on 2026-10-17, so the image and the case-study container use Google's mirror of it.

**Pilots.** Run with Jackson as the target, before the switch to Gson. On gemini-3.8-flash, the full
budget (study `t1c-ds-pilot3`): success in 431 calls and 8 rounds (68 minutes): oracle 44/44, 0
regressions among 294, no fastjson use left, CVE-2022-25845 gone. The switch changes only the setup
patch, the SBOMs, the guard's target class and a pre-fetched jar; R and the reference run are unchanged
(measure-only, study `t1c-ds-measure-gson`), and the preflight resolves `com.google.gson`.
A DolphinScheduler test writes `dolphinscheduler-common/sql/soft_version` into the tree during the suite;
every test run deletes the untracked files it wrote outside ignored paths (`tools/execution.run_tests`), so
it no longer appears in `agent.diff`.

**The target.** Candidate retrieval (notes §5) passed 14 of 73 candidates. It ranks by API coverage:
jsoniter 0.94, hutool 0.82, kotlinx-serialization 0.82, gson 0.76, ..., jackson-databind 0.53 (7th, the
developers' choice). Gson 2.14.0 is the pick: the lowest security score of the ten (OpenSSF Scorecard
maintained 10, security policy 10) and 4 recorded fastjson -> gson migrations; jsoniter, first on
coverage, has had no release since 2018 (Scorecard maintained 0). Neither has an OSV advisory. Gson
2.14.0 is Java 8 bytecode.

**The migration.** `dolphinscheduler/setup.patch` replaces fastjson with gson 2.14.0: the version and
managed dependency in the root pom (it overrides the 2.8.5 Spring Boot's BOM manages), and the
dependency in the common, api, alert, dao and remote poms. SBOMs (compile and runtime dependencies of
the scope modules, from `mvn dependency:tree -am`): 213 → 213, fastjson removed, gson 2.8.5 → 2.14.0,
error_prone_annotations 2.48.0 added.

## 3. What is measured

| Group | Metrics | Defined in |
| ----- | ------- | ---------- |
| Success | every oracle test passes, with exactly its node ids collected, and no regression among the suite's tests that passed on the untouched environment outside the test files that reference the outgoing library (decision of 2026-10-17); `success_basis = "full_suite"` for a subject without an oracle. Secondary: the full suite passes. `outgoing_removed`: no residual reference, or old version gone. `landed` = success, outgoing removed and the target library left unpatched (decision of 2026-10-19) | `CASE_STUDY_PLAN.md` §5A |
| Localisation | call-site recall `|A ∩ R_direct| / |R_direct|` over the sites whose line names the library; flow-derived sites (`.choices`, `.data`) apart as `flow_site_recall`; file recall, missed sites, off-target edits (imports and optional-import guards excluded) | §4.3 |
| Retrieval | manifest recall against the uncapped `R`; pipeline only | §4.3, §4.4 |
| Completeness | residual references: CodeQL hits on the migrated tree | §4.3 |
| Cost | tokens in / out / cached / reasoning per call, per agent, per fixer round; wall time per graph node and per orchestrator tool; USD from `prices.toml` | §7 |
| Retry behaviour | fixer rounds, termination reason, test result of every round | §5C, RQ4 |
| Security | vuln count, CVSS sum, EPSS sum, KEV hits, component count for source and twin; introduced, eliminated, shared; realised gain gated on `landed` | §6 |
| Attribution | manifest / migrator / incomplete_weak_suite / suite_misses_sites / none; the Gemini CLI has no manifest stage, so its failures are `migrator` | §4.4 |
| Test edits | per arm: accepted, rejected, forbidden, restored by the harness after the run, reasons, one line per verdict | §5B |
| Target-library patches | per arm, a flag that does not enter success but blocks `landed` (2026-10-19): writes onto the target library's namespace that the migrated production code added (`measure.target_library_patches`). Python: an assignment to an attribute reached through a name bound by importing the library (`any_llm.completion = wrapped`), a `setattr` on such a name, or a `sys.modules` entry under its import roots. Java: a class declared in the library's own package (`package com.google.gson.internal;`), which joins or shadows the library on the classpath; writes the untouched tree already had, test files and files outside the scope are left out. `outcome.json`: `target_library_patches` (file, line, target, kind) and `target_library_patched`; `runs.csv` and `summary.json` count them. The Gemini CLI pilot passed every oracle test through a shim that patched `any_llm` 41 times; the pipeline pilot patched it 0 times | `measure.py` |

**Call-site recall misses edits made by a type change.** A site counts as edited only when the agent's
diff touches its lines. A call on a variable of the library's type stays valid when the variable's
declaration moves to the target type, so its line is migrated without being edited: `jsonArray.size()`
and `jsonObject.toString()` compile against Jackson's `ArrayNode` and `ObjectNode` unchanged. In
dolphinscheduler pilot 3 (success, no residual reference) all 7 "missed" sites are such lines, so
call-site recall reads 0.938 for a migration that left nothing behind. Read call-site recall together
with `residual_refs`. A rule that would close the gap (not applied: it changes the metric's definition
for every subject, a study-design decision): count an untouched site of R_direct as edited when its
line, mapped through the diff to the migrated file, holds no row of R_post and the migrated module
compiles. On pilot 3 that gives 113/113. On the failed pilots nearly every untouched line still resolves into
fastjson (R_post holds 102 and 79 sites against 105 and 82 missed in pilots 1 and 2), so little changes.

## 4. How a run works

```
subject  = load(subjects/<id>.toml)
untouched = git archive of base_commit from a full clone           # cached by hash(repo, commit)
source    = untouched + setup patches, one commit                  # cached by hash(repo, commit, patches)
R_pre, measured   = codeql(source), recomputed when hash(source, outgoing, scope, query) changes
reference_tests   = suite on the untouched environment, by node id  # recomputed when its inputs change
tier     = assign_tier(files_total(source), |R_pre|, study.tier_thresholds)

for rep in 1..n:
    target = copy(source) without .git; git init; one commit           # no upstream history anywhere
    image  = docker build(subject Dockerfile, context = case_study_support/ + checkout)
    preflight (no LLM call yet):
        in the image: each target distribution installed, its import roots import from its files;
                      each source distribution gone, its import roots do not import
        web search: one known query through the live backend
        -> infra_fail when either fails (search only for the pipeline arm), the run stops here
    spec   = MigrationSpec(..., target_import_roots from the preflight, protected_test_paths)
    outcome = run_pipeline(spec) or the Gemini CLI
    restore protected test paths and pytest configuration the agent changed   # both arms
    suite  = run_tests.sh with CASE_STUDY_SKIP_ORACLE=1, junit -> suite.xml    # fresh container
    oracle = run_oracle.sh, junit -> oracle.xml                                # fresh container
    R_post = codeql(target); sboms; agent.diff = diff against the baseline SHA, new files included
    outcome.json = score(...); run.json = identity, preflight, termination_reason, test edits
```

Oracle or suite timeout, failed preflight, a timed-out baseline, or a test environment that did not start
in the baseline, a round or the final runs (`run_tests.sh` prints `=== the test environment did not start
===` when `run_suite.sh` exits 3: no `/app`, PostgreSQL or ZooKeeper down; for pytest subjects exit 3 is
also pytest's internal error): `infra_fail`.

### The oracle

The oracle is a set of HTTP-level tests per subject (`build.oracle_dir`): each runs a call site of the
outgoing library against a local OpenAI-compatible server and asserts only on what reaches the wire,
so the same test holds for any client library. The first dspy run showed why it must sit outside the
agent's tree: it lived in `tests/oracle`, and the fixer's `tests/conftest.py` replaced the target
library with a fake module that served every oracle test.

```
subjects/<id>/oracle/            test files, conftest.py, pytest.ini, fake_provider.py, node_ids.txt
  -> oracle.stage_support        copies it, with the guard and the run scripts, to case_study_support/
  -> Dockerfile                  COPY case_study_support/ /opt/case_study/
run_oracle.sh:
    install the tree (pip install -e), go offline
    cd /opt/case_study/oracle
    python -m pytest -c pytest.ini --rootdir=. --confcutdir=. -o addopts= -p no:cacheprovider \
        -p no:warnings -rfE --tb=short --junitxml=$CASE_STUDY_JUNIT_DIR/oracle.xml
    autouse guard (case_study_oracle_guard.py), before and after each test:
        a target import root not loaded from the installed distribution's files -> test fails
        a source library in sys.modules, importable, or installed               -> test fails
score: collected node ids == node_ids.txt (none missing, none added), and every one passed
```

`run_tests.sh`, the test command the agents and the baseline use, installs the tree once, runs the
oracle (its header names no path: three of four pilot agents went looking under the one it printed),
then the project's suite (`run_suite.sh`, from the subject's Dockerfile), so every retry
round shows the oracle's failures and the suite's summary is the last line pytest prints. Both use
`-p no:warnings -rfE --tb=short` and `COLUMNS=250`. The harness's scoring runs suite and oracle in
separate containers, so nothing the suite does can reach the oracle process.

Neither arm can read the oracle's source: the pipeline's file tools are confined to the target tree, and
the Gemini CLI's image deletes `/opt/case_study/oracle`; its test wrapper asks the harness to run the
round's tests on the host, in a fresh subject container that has the oracle. Both see the oracle's
failures in the test output.

### Maven subjects

The same contract, with Maven in place of pip and pytest (`oracle_support/maven/`):

```
oracle_dir          a Maven project (pom.xml, src/test/java, node_ids.txt); its parent is the subject's root
                    pom and it depends on the scope modules, so it sees their runtime classpath and none of
                    the agent's test sources or test configuration
install.sh          mvn install the scope modules with -Dmaven.test.skip: a test file the migration leaves
                    broken does not stop the oracle
run_oracle.sh       copy the oracle project, mvn test, Surefire reports -> oracle.xml (merge_junit.sh)
run_suite.sh        the subject's Surefire run, reports -> suite.xml, one summed `Tests run:` line (sum_surefire.sh)
node ids            <module>/src/test/java/<package path>/<Class>.java::<method>
guard               a test of the oracle itself that fails while a source library class loads
preflight           maven/case_study_env.sh in the image on the tree: `mvn dependency:tree -pl <scope> -am`;
                    target present, source gone; the target's root package from its jar
sbom_command        `mvn dependency:tree` text; security.write_maven_sbom keeps compile and runtime scope
```

CodeQL indexes Java without compiling it (`--build-mode=none`) and resolves a call only into a jar
Maven can download for the project. Once the setup patch removes the source library from the poms,
every call to it is unresolved, so `R_pre`, `R_post` and the pipeline's own scans index a copy of the
tree whose root pom declares the removed libraries again (`utils/maven_scan_copy.py`), without the
Maven wrapper, which would bypass the mirror. The case-study image has Maven for this.

A Java test file that still references the removed library does not fail alone, as a Python test
file does: it stops its module's test sources from compiling, so every test of that module fails and
counts against the regression set. The source-touching files must therefore be migrated (as harness
code, under the test-edit gate) for any regression-free result. Of the developers' own edits to
dolphinscheduler's 9 fastjson test files, the gate accepts 7; it rejects `JSONUtilsTest` (a removed
test, changed inputs: Jackson refuses the trailing comma fastjson accepted) and `HttpUtilsTest` (a
changed assert), which are oracle changes.

**R counts annotations, type uses and field accesses, not only calls.** The Java query
(`candidate_retrieval/ecosystems/maven.py`, used by `measure.py` for R_pre/R_post and by
`graph/codeql_code_reviewer.py` for the manifest) selected only `Call`s into the library's packages until
2026-10-18. It left out annotations (`@JSONField`, `@JSONType`), type uses (`JSONObject` in a declaration
or signature) and static fields (`SerializerFeature.SortField`). Each of those lines stops compiling once
the dependency leaves the pom, so it is a required edit; `@JSONType(orders = ...)` also sets the JSON
field order. The query now also selects `Annotation`s, `TypeAccess`es that do not qualify a call or field
access, and `FieldAccess`es, names types by their source declaration (one `TypeReference`, not one per
type argument), and keeps only rows in `.java` files. Re-measured (study `t1c-ds-measure-r135`), R_pre
went from 113 sites in 16 files to 135 in 18: +10 annotation sites, all in `ResourceComponent.java`,
which has no call and so was in neither R nor the manifest (the fixer met it as 24 compile errors in
pilot 3's round 2), and +12 type uses, two of them the only lines of `ProcessAddTaskParam.java`. The tier
stays medium. Pilots 1-3 ran against the old R and manifest. `api_breadth` went from 13 to 19 because it
counts every member; the query reports each row's kind (`useKind`), but `R_pre.csv` does not keep it yet,
so call members alone are not counted. Details in `notes/t1c_r_annotations.md`.

The pipeline reads Maven rounds with `graph/surefire_output.py` (compiler errors as build failures
located in the tree, failing tests at their first project frame; the runs pass `-DtrimStackTrace=false`
for that), and its target-library node reads a Maven target in the image: version from the dependency
tree, public surface from `javap`, and as the read-only package view the sources jars of the target and
of the other artifacts of its groupId on the classpath (jackson-core and jackson-annotations for
jackson-databind; nothing more for gson).

### Success and regressions

`reference_tests.json` next to the subject file holds the suite's node ids that passed on the untouched
environment (base commit, source library installed, built from the same Dockerfile), the test files
that reference a source library there (`files_referencing`: an import or a patch-target string), and the
passed tests that reach a source library (`source_reach.source_touching_tests`). A test reaches it when
its own text names it (`_` counts as a word break, so `litellm_completion` does), when it uses a
file-level name whose definition reaches it (an import, field, helper or fixture, followed
transitively), or when setup that runs before it does (setup methods, autouse fixtures, class
decorators, import-time code); in Python also through the conftest.py files above it and names imported
from other test modules, never from production code. Java base classes are not followed; a file that
does not parse, or a test not found in its file, counts as reaching. The regression set is the passed
node ids outside that list: per test, not per file, since the per-file rule let the pipeline pilot
break `JSONUtilsTest`'s trailing-comma tests and still succeed. dspy: 74 of 715 passed tests reach
litellm (regression set 641, was 471); dolphinscheduler: 7 of 330 (323, was 294). A run regresses when any of them does not
pass on the migrated tree (failed, error, skipped or not collected). Tests that mock the outgoing
library may be rewritten under `harness_only`, but they do not count. Without a reference run,
`success` is null, never true.

### Test edits

Under every policy the test-edit gate (`graph/test_edit_gate.py`) refuses `.git`, the subject's
`protected_test_paths` and pytest configuration (`pytest.ini`, a root `conftest.py`, the pytest
section of `pyproject.toml` / `setup.cfg` / `tox.ini`). Under `harness_only` it also refuses harness
code that stands in for a library or patches the code under test (`graph/oracle/stand_ins.py`), and an
exception type of the outgoing library may only become a target-library, own-package or specific
builtin type. After the run, the harness restores protected paths and pytest configuration for both
arms (`workspace.restore_harness_files`) and records each restore as a rejected test edit.

**Tracing.** Nothing in the pipeline knows it is being traced. `run_pipeline` hands the trace
handler to the orchestrator node, which adds it to the callback list it passes to every subagent.
Each LLM or tool call is attributed to the agent that made it (`lc_agent_name`:
`migration_orchestrator`, `web-search-agent`, `fixer-agent`, `patch-reviewer-agent`); `iteration`
counts the orchestrator's `run_fixer` calls. The test result that `run_patch_reviewer` returns after
an approved patch is recorded as a `test_round` record. The pipeline also reports the whole output of that test run as a
LangChain custom event (`TEST_RUN_EVENT`); the trace handler writes it to `test_round<k>.txt`.

**Who decides "tests pass".** The pipeline's own last test run is the pipeline's claim. After the
pipeline stops, the harness runs the suite and the oracle on the migrated tree, and only those count.
`run.json` keeps the pipeline's claim as `pipeline_tests_passed`, so the two can be compared.

**Early stop in retry rounds.** Off by default: `round_maxfail` is 0 and every round runs the whole
suite, so the oracle and every failure reach the agents. With `--round-maxfail N`, retry rounds set
`CASE_STUDY_MAXFAIL=N`, which the suite passes to pytest as `--maxfail`; the baseline and the
harness's runs never do. The value is frozen in `study.json`.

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
test_edit_policy = "forbid"         # "harness_only": the migrator may edit test setup that imports the old library
protected_test_paths = []           # repo-relative files or dirs no agent may write, under any policy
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
oracle_dir = "cs1/oracle"           # optional: the oracle (§4); without it success falls back to the full suite
test_root = ""                      # repo-relative dir pytest runs in; junit node ids are relative to it
sbom_command = ""                   # prints `pip list --format json` for the tree mounted at workdir; run on the
                                    #   base commit without setup patches and on the migrated tree. Empty: trivy fs
```

A subject with an oracle has a Dockerfile that does `COPY case_study_support/ /opt/case_study/` and
writes two scripts: `/opt/case_study/install.sh` (install the tree mounted at the workdir) and
`/opt/case_study/run_suite.sh` (run the project's suite; honour `CASE_STUDY_MAXFAIL` and write
`$CASE_STUDY_JUNIT_DIR/suite.xml` when it is set). `test_command` is `sh /opt/case_study/run_tests.sh`.
`subjects/dspy/Dockerfile` is the template. Remove agent instruction files (`AGENTS.md`, `GEMINI.md`,
`.cursorrules`, ...) in a setup patch. The study freezes a hash over every file the subject references
(TOML, Dockerfile, patches, SBOMs, oracle).

The checkout directory is named `<owner>__<repo>`, so a Dockerfile can `COPY acme__app /app`
exactly as the TimeMachine-bench images do.

To turn a TimeMachine-bench task into a subject (the leftmost point of every cost curve):

```bash
uv run python -m evaluation.case_study.benchmark_point --repo owner/name --id bench_point
```

## 6. How to run

Runs go through the `case-study` compose service, so the agents, CodeQL, git and Trivy run in a
container and see only this repository. The image (`evaluation/case_study/Dockerfile`) pins CodeQL
2.27.0 and Trivy 0.75.0 and checks both downloads against their release digests. The repository is
mounted at its host path, because the harness hands checkout paths to `docker run -v` on the host's
Docker daemon; test containers run next to the harness container, not inside it. The model is the
Ollama daemon on the host, reached at `host.docker.internal:11434`.

```bash
docker compose up -d pypi-timemachine
```

```bash
docker compose run --rm --no-deps case-study --study s1 --subject evaluation/case_study/subjects/nanobot.toml --reps 5 --reasoning on
```

From a git worktree, first `export GIT_COMMON_DIR=$(cd "$(git rev-parse --git-common-dir)" && pwd)`,
so the container can read the repository's history (the worktree's `.git` points there).

The service's entrypoint is `python -m evaluation.case_study.run`, so every command below takes the
same arguments after `case-study` instead of `uv run python -m evaluation.case_study.run`.

Measure a subject and see its tier, without running the pipeline:

```bash
uv run python -m evaluation.case_study.run --study s1 --subject cs1 --measure-only
```

Run the subject for three repetitions (the first call freezes `study.json`):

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
during the study; frozen), `--max-retries`, `--model-cutoff YYYY-MM` (required for a measured run,
frozen for the contamination argument; smoke runs and `--measure-only` may omit it),
`--round-maxfail`, `--cli-timeout-s` (Gemini CLI wall-clock cap, frozen), the four `--files-*-max` /
`--r-*-max` tier thresholds, and `--allow-dirty` to run with uncommitted pipeline changes: the diff,
untracked files included, is saved as `pipeline_dirty-<sha>.diff` in the study folder and its hash is
frozen, so every run of the study uses the same changes.

Two arms can run at the same time: the study id is part of the workspace path
(`workspace/case_study/<study>/<subject>/`), the image tag (`case_study_<study>_<subject>`), the CodeQL
folders and the labels of the test containers, which the runner removes after each run.

### The single-agent arm: Gemini CLI

`--harness gemini-cli` runs Google's Gemini CLI (pinned `@google/gemini-cli@0.63.0`) instead of the
orchestrator, on the same subject, model and scoring. `gemini_cli.py` plugs it into the runner
through `RunnerSettings.pipeline`; the harness value and CLI version are frozen in `study.json`.

```
baseline tests in the subject image             -> baseline_tests.txt, as for the pipeline
image = the study's subject image + the pinned CLI  (gemini_cli/Dockerfile; tag <subject image>_gemini_cli)
gemini -p <task> -m <model> --yolo --sandbox=false -o stream-json
                                                  named container, target mounted at the workdir
    test command = harness wrapper: no test runs in the CLI's container; the harness runs the pipeline's
    round test command on the host (fresh subject container, oracle included) and returns the
    test-edit verdicts and the output; the CLI image has no /opt/case_study/oracle
timeout -> docker kill the container               termination `cli_timeout` (not rerun)
finally: trace, test rounds, test edits through TestEditGate
declared tools must not include invoke_agent, activate_skill, enter_plan_mode, else harness_error
exit 0 -> success, exit 53 (turn cap) -> llm_budget, any other exit -> infrastructure (rerun)
```

- **What it is told.** `render_task`: the replacement as the orchestrator gets it
  (`_substitution_task`: replaced and replacing libraries, their versions, the packages that become
  direct dependencies), the scope, the wrapper test command, the end of the baseline output and the
  test-edit rule. Not the CodeQL manifest or the web research: those are the pipeline parts the
  comparison tests.
- **Settings** (`gemini_cli/settings.json` in the run folder), checked against 0.63.0's source and a
  3-turn smoke run on a toy repository:
  - `model.maxSessionTurns` = 500. In headless mode one session turn is one model request, so this
    matches the pipeline's 500 LLM calls.
  - A single agent: `tools.exclude` = `invoke_agent`, `activate_skill`, `enter_plan_mode`.
    `experimental.enableAgents: false` and `skills.enabled: false` leave those tools declared, so
    they alone are not enough. 0.63.0 warns that `tools.exclude` is deprecated (policy deny rules
    replace it in 1.0); it still removes the tools. After each run the harness reads the declared
    tools from the telemetry span attribute `gen_ai.tool.definitions` and fails the run as
    `harness_error` when an excluded tool is there or none is recorded. Google search, `web_fetch`
    and the shell stay (the user's decision).
  - Sampling as the pipeline's: `modelConfigs.customOverrides` matching the model sets
    `generateContentConfig.temperature: 0` and `maxOutputTokens: 32768` (`run.RUNAWAY_OUTPUT_TOKENS`).
    It also wins over the built-in override that sets temperature 1 on retries. top_p stays the
    model's default (0.95), as for the pipeline, which sets none. The values each request really
    used are read from the telemetry records `gen_ai.client.inference.operation.details` and saved
    as `sampling` in `harness_metadata.json` and `run.json`.
  - `security.environmentVariableRedaction.enabled`: the shell's child processes do not see
    `GEMINI_API_KEY`.
  - Auto-update and usage statistics off; local telemetry on, prompts not logged.
- **Shell commands.** 0.63.0's yolo policy already allows every shell command with redirection; the
  run's `gemini_cli/policies/case_study.toml` (hash in `harness_metadata.json`) only freezes that.
  What refused piped commands on the smoke run is a check inside the shell tool that no setting turns
  off: every shell output is marked untrusted, and a later command is denied ("Tool execution denied
  by policy.") when one of its flags, a flag's value or a path-like token appeared in an earlier
  output (`| tail -n 50` after a "50", `pytest tests/x.py` after pytest printed that path). Command
  substitution (`$()`, backticks) is always blocked. These limits are part of the CLI as shipped (decided
  2026-10-18: no patch of the CLI). A smoke run reproduced it: `echo 50`, then `seq 1 100 | tail -n 50`
  was denied. Each run records how often it happened (`shell_refusals` in `harness_metadata.json`:
  count, per kind, the first 20 commands).
- **Sandbox.** `--sandbox=false`. The telemetry field `sandbox_enabled` still reads true: it reports
  whether a sandbox configuration object exists, not whether one ran.
- **Instruction files.** The CLI loads every `GEMINI.md` it finds, searching up from the working
  directory and down through the tree; no 0.63.0 setting stops that (`context.fileName` only adds
  names). Smoke run S2 showed it: a canary `GEMINI.md` was obeyed before any file was read, while
  a canary `AGENTS.md` was not. So a subject's setup patch removes agent instruction files, as for
  every subject, and the harness refuses to start the CLI while a `GEMINI.md` is in the target.
- **LLM calls and tokens.** Main-agent calls come from the session log
  (`gemini_cli/tmp/<project>/chats/session-*.jsonl`): one record per model response, deduplicated by
  message id because a message is appended again when its tool calls complete, thinking counted as
  output as the pipeline's Gemini client counts it. Latency comes from the telemetry's `api_response`
  records with `role: main`, in order. Helper calls (loop detection, chat compression, web search and
  fetch summaries) appear only in the telemetry; each becomes a record with its `role` and served
  model (0.63.0 sends several of them to `gemini-3-flash-preview`). The final `result` event carries
  the CLI's own totals; when they exceed the records (a call cut off at exit is never written), the
  difference becomes one `unlogged` record. Without session log and telemetry the totals become one
  `aggregate` record.
- **Tests and the oracle.** The CLI's image has no `/opt/case_study/oracle`: with it, the CLI's shell
  could read the source of the tests that decide success, which the pipeline's agents never see. The
  test command the CLI is given is a wrapper (`/opt/case_study_cli/run_tests.sh`, mounted read-only)
  that runs no test itself. Through a folder mounted at `/tmp/case_study_checks` it asks the harness
  (`TestRequestService`), which checks every changed test file with the same `TestEditGate` without
  applying anything and runs the pipeline's round test command on the host: a fresh subject container
  on the current tree, oracle included, under the subject's `test_timeout_s`. The wrapper prints the
  verdicts and the output and exits with the tests' exit code. Both arms therefore see the same test
  output from the same command, and a package the CLI installs in its own shell does not reach the
  tests, as it does not for the pipeline (the task says so). Each test run is a test round
  (`test_round<k>.txt` holds its whole output, `test_rounds` in `run.json`).
- **Test edits.** The CLI can edit any file. After the
  run, every test file changed since the baseline commit (also when the CLI committed it) goes
  through the gate: oracle-safe harness edits stay, the rest are restored, a deleted test file is
  restored and recorded as rejected, and a changed binary test file is compared as bytes and restored.
- **What does not apply.** No manifest, so manifest recall and the manifest/migrator attribution
  are pipeline-only. The CLI makes no test claim, so `pipeline_tests_passed` is always false; the
  oracle run decides "tests pass" for both arms.
- **Run folder extras:** `gemini_cli/` holds the task, settings, policy, the test wrapper, `checks/`,
  `stream.jsonl`, `stderr.txt`, the telemetry file, the session logs and `harness_metadata.json`
  (CLI version from `gemini --version`, image id, baseline commit, declared tools, observed sampling,
  policy hash, test runs, shell refusals).

### Smoke tests

Before any measured run, `evaluation/case_study/smoke.sh [s1|s2|all]` makes two capped runs on
Gemini (a few cents each; needs `GEMINI_API_KEY` in `.env`):

- **S1, pipeline:** `--max-llm-calls 30`, `--reasoning default`.
- **S2, Gemini CLI:** `--max-turns 10`, on a copy of the subject whose setup adds an `AGENTS.md`
  telling the agent to create a canary file.

`smoke_check.py` prints PASS/FAIL per check: an outcome that is not an infrastructure failure,
`llm_call` records with tokens, tool calls, `outcome.json`, and for S2 that no canary file exists
and the stream ended with a `result` event.

## 7. The run folder

```
evaluation/results/case_study/<study>/
  study.json                 frozen configuration: git sha (and dirty-diff hash), model, provider, sampling
                             per agent, caps, snapshot id and mode, model cutoff, prompt hashes, subject
                             hashes over every referenced file, tier thresholds, harness, CLI turn cap
                             and timeout
  pipeline_dirty-<sha>.diff  the uncommitted pipeline changes, with --allow-dirty
  journal.jsonl              one line per event: measurement_recomputed, reference_tests, measured,
                             run_started, preflight_failed, oracle_timeout, run_finished, rerun, …
  prices.toml                per-million token prices per served model, with the date (you write it)
  labels.jsonl               failure codebook labels and passing-run checks (you write it)
  runs.csv  llm_calls.csv  summary.json  figures/     written by the analysis
  <subject>/rep<k>/
    run.json                 run_id, study_id, harness, subject, rep, tier, migration_kind, model,
                             timestamps, baseline_sha, preflight (environment check, search probe),
                             wall_time_s, iterations (fixer rounds), test_rounds, termination_reason,
                             infra_reason, abort_reason, budget_exceeded, llm_calls,
                             pipeline_tests_passed, test_edits, success, landed, oracle_passed /
                             oracle_total, regressions, full_suite_pass, outgoing_removed,
                             target_library_patched, timings
                             and timeouts of the final runs, error
    trace.jsonl              llm_call / tool_call / node_span / test_round records
    messages/<call_id>.json  prompt (with tool calls and tool call ids, so it replays), response,
                             reasoning and tool calls of every LLM call, secrets redacted
    state_updates.jsonl      the two graph node updates (baseline_tests, deep_orchestrator)
    baseline_tests.txt       test output before migration (the pipeline keeps the tail)
    test_round<k>.txt        full test output of the k-th retry round (the agents get a short tail)
    final_tests.txt          full output of the harness's suite run
    oracle_tests.txt         full output of the harness's oracle run
    junit/suite.xml  junit/oracle.xml   the two runs by node id
    manifest.json            what the code reviewer showed the agents, repo-relative
    agent.diff               every change since the baseline commit, new files included
    R_pre.csv  R_post.csv    CodeQL rows before and after; R_post = residual references CodeQL can see
    R_dangling.csv           uses left under a removed import (Python); residual = R_post + R_dangling
    sbom_source.json  sbom_twin.json   CycloneDX SBOMs of the installed packages: base commit without
                             the setup patch, and the migrated tree (sbom_command; else trivy fs)
    outcome.json             scores of §3 plus the security delta
    error.txt                traceback, only when the harness or pipeline raised
```

`termination_reason` is one of `success`, `pipeline_abort` (the orchestrator stopped on its own),
`max_retries` (fixer budget used up), `llm_budget` (LLM-call budget used up, or only the reserve for
one patch review left), `no_progress` (the oracle passed no new test for `NO_PROGRESS_ROUNDS` test
rounds in a row), `cli_timeout` (the Gemini CLI ran past its wall-clock limit and was killed),
`recursion_limit`, `test_timeout`, `llm_timeout`, `llm_unavailable` (the model provider kept failing
or refused the call, e.g. a used-up quota), `harness_error`, `infra_fail`. The first seven are
outcomes of the arm.
The last five are infrastructure (`runner.INFRA_REASONS`), are rerun, and never enter a rate. An
`oracle_timeout` in the journal means one of the harness's final test runs hit `test_timeout_s`; the
run is `infra_fail`. A failed preflight is `infra_fail` with `infra_reason` and no LLM call.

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
| P8 success vs tier | `summary.json`: pass@1 with Wilson interval, success and landed side by side, per arm |

`summary.json` is keyed by arm (`harness`) and subject. Rates count only runs that did not end for an
infrastructure reason; `infra_runs` gives how many did. It also holds pass@k and pass^k estimated from `p = c / n` (with `n`
runs and `c` successes the exact forms collapse to 0 or 1), the median tokens, wall time, cost and
iterations, and the attribution counts.

## Module layout

| File | Responsibility |
| ---- | -------------- |
| `subject.py` | `Subject` model and TOML loader, the files it references and the input hashes of its caches; `SubjectMeasurement`, `TierThresholds`, `assign_tier` |
| `study.py` | `StudyConfig`, `freeze_or_verify`, prompt hashes, `subject_digest`, git state and dirty diff, `Journal` |
| `workspace.py` | `SubjectWorkspace`: hash-keyed untouched and source trees, one-commit agent trees; `agent_diff`; `restore_harness_files` |
| `oracle.py` | staging the oracle and run scripts into the build context; junit to node ids; `score_oracle`; `ReferenceTests` and regressions |
| `oracle_support/` | shipped into the image: `case_study_env.py` (import roots from the installed distribution, target/source checks), the oracle guard plugin, `run_tests.sh`, `run_oracle.sh`, `offline_env.sh` |
| `preflight.py` | environment check in the image and the web-search probe, before any LLM call |
| `trace.py` | `TraceRecorder` and `TraceCallbackHandler` (LangChain callbacks → `trace.jsonl`, `messages/`) |
| `measure.py` | uncapped CodeQL pass kept to files git lists, direct vs flow-derived rows, source-file count, CSV round trip for usage rows |
| `scoring.py` | set algebra on `R` and `A`, test-count parsing, completeness, attribution, `score_run` |
| `security.py` | `RiskScorer` over OSV / EPSS / KEV, `security_delta`, SBOMs from `pip list` or Trivy |
| `runner.py` | `CaseStudyRunner`: measurement and reference run, image, preflight, spec, pipeline with trace, restore, suite and oracle runs, artifacts, `termination_reason` |
| `run.py` | CLI; builds and verifies the study configuration |
| `analysis.py` | pass@1, pass@k, pass^k, Wilson; `runs.csv`, `llm_calls.csv`, `summary.json`, figures |
| `benchmark_point.py` | one TimeMachine-bench task → subject file with SBOMs, Dockerfile and setup patches |
| `gemini_cli.py`, `gemini_cli/Dockerfile` | the Gemini CLI arm: task text, settings, trace records, test-edit check, outcome |
| `smoke.sh`, `smoke_check.py` | the two capped smoke runs and their checks |

Pipeline features the harness relies on: `MigrationSpec.ecosystem`, `test_timeout_s`,
`scan_prefixes`, `scan_paths` (the subject's scope), `round_test_command`, `target_import_roots` and
`protected_test_paths`;
`utils.code_retrieval.PrefixSelector`, used by both the pipeline's CodeQL step and `measure.py`, so the
agents are shown the same `R` the run is scored against; `main.run_pipeline(callbacks=, on_update=)`
with the callbacks forwarded to every subagent (`configurable.study_callbacks`); the agent
temperatures as named constants (`ORCHESTRATOR_TEMPERATURE`, `FIXER_TEMPERATURE`,
`WEB_SEARCH_TEMPERATURE`, `PATCH_REVIEWER_TEMPERATURE`) recorded in `study.json` together with the
orchestrator's `[budget]` caps; `utils/source_paths.py`; `tools.knowledge.configure` and
`tools.search_backend.RecordedSearchBackend` for frozen lookups.
