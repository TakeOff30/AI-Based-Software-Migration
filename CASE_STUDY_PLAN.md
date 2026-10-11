# Case Study Plan v2 — Moving off litellm's vulnerable proxy server

This plan describes a second evaluation, next to the TimeMachine-bench runner in `evaluation/`. It
asks two coding-agent harnesses to move two real Python repositories off a vulnerable release of
litellm's proxy server. One harness is this repository's multi-agent pipeline. The other is Gemini
CLI, a single agent. Both run on the same model. The study measures whether each harness lands the
migration, what it costs in tokens, and where it fails.

The harness that executes this plan is `evaluation/case_study/`; its README explains how to operate
it. The work is split into tasks T0–T8 in `CASE_STUDY_TASKS.md`. Status: **protocol v2, draft**. It
is frozen at the git tag `case-study-v2-freeze` (T6) before any measured run. Numbers that depend
on the two repositories are marked **TBD (T1/T4)** until those tasks fill them in.

Version 1 of this plan had one subject, HKUDS/nanobot. Its four pilot runs tuned the harness and
are kept in `CHANGELOG.md` as the tuning record. §3.3 explains why it is no longer a subject.

---

## 0. What kind of study this is

Runeson and Höst (2009), following Yin, sort case studies by two choices: one case or several, and
one unit of analysis or several. A **unit of analysis** is the thing each observation is about,
inside the case. This study is an **embedded single-case design**:

- **The case** is one situation: a Python project that runs litellm's proxy server from its own code
  must move off a release that has a known-exploited vulnerability (§3.1).
- **Two units of analysis** sit inside that case: a smaller and a bigger repository in that
  situation (§3.4). Each is migrated by both harnesses.

In the strict sense this is not a case study of a real-life phenomenon in its context. It is a
small-scale evaluation of tools: the researcher selects the repositories, runs the tools on them
and observes. Wohlin (2021) found that about half of the papers labelled "case study" do not meet
the definition; this chapter uses the label for readability and states the qualification here. What
the design keeps from case-study methodology:

- a protocol written and frozen before the measured runs;
- rich context per repository;
- a chain of evidence from raw files to every claim;
- a report of validity threats in all four categories (§11).

The study has two parts. **Part A** is the migration runs (§8). **Part B** evaluates the
replacement chosen for each repository: does it remove the vulnerability, and what does it bring in
(§3.5).

---

## 1. Why a second evaluation

TimeMachine-bench measures one thing well: `pass@1` and `prec@1` on small, single-library version
bumps that have a human gold patch. Measured on the verified split shipped in this repo (n = 100):

| Property of a benchmark task       | Value                 |
| ---------------------------------- | --------------------- |
| Median Python lines                | 1,310                 |
| Median Python files                | 14                    |
| Median executed tests              | 19                    |
| Median gold lines to edit          | 2 (max 54)            |
| Call sites into the target library | 2 – 6 (5 local repos) |
| Rated easy (< 15 human minutes)    | 64 %                  |

It cannot answer four questions:

1. **What does scale cost?** Every task sits in the smallest stratum on every axis. Nothing
   measures tokens and time as repositories and call-site counts grow.
2. **What happens on harder migrations?** The benchmark has single-library bumps only. Replacing a
   library with another is out of reach. No runnable substitution benchmark exists.
3. **Where do failures come from?** A failed run yields `all_passed = False` and nothing else. The
   benchmark has no metric that separates a retrieval miss from a wrong patch or a weak test suite.
4. **Is the multi-agent design worth its cost?** The benchmark runs one harness. It cannot say
   whether a general single-agent harness on the same model would do as well for less.

The case study is a different experiment with a different metric set. It is not the benchmark on
another repository.

---

## 2. Research questions

| ID      | Question                                                                          | Primary metrics                                            |
| ------- | --------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| **RQ1** | Does each harness land a migration that removes the priority vulnerability?       | tests pass, landed, call-site recall, residual references (§5A) |
| **RQ2** | What does one such migration cost, and which part of the harness spends it?       | tokens per agent and per fixer round, wall time, tokens per call site (§7) |
| **RQ3** | When a run fails, where does it fail?                                             | codebook label (§5C.1); for the pipeline also manifest vs. migrator vs. oracle (§4.4) |
| **RQ4** | Do retries make progress, or repeat the same failure?                             | failure signature per round, termination reason (§5C)      |
| **RQ5** | Multi-agent or single agent: does the pipeline's extra cost buy more landed migrations? | RQ1 and RQ2 per arm and per repository (§8.4)        |
| **RQ6** | Is the migrated project safer, and does the gain survive the migration?           | priority CVE eliminated, introduced advisories and their reachability (§6, §3.5) |

**Hypothesis for RQ5, stated before the runs:** *the multi-agent pipeline spends more tokens but
completes the migration more often than a single-agent harness.* "Completes" means `landed` (§5A).
The result is reported whichever way it turns out. §8.4 gives the reading rule.

RQ1, RQ2 and RQ5 are the centre of the chapter. RQ3 and RQ4 are the behavioural findings the
benchmark cannot produce.

---

## 3. The case

### 3.1 The priority vulnerability: CVE-2026-42208

litellm is a Python library that wraps many model providers behind one call
(`litellm.completion`). It also ships a **proxy server**: an HTTP service, built on FastAPI, that
sits in front of those providers. The proxy hands out its own API keys, checks them on every
request, tracks spend per key and stores keys and provider credentials in a database. A team runs it
so that its applications never hold the provider keys themselves.

**CVE-2026-42208** (GHSA-r75f-5x8p-qvmc) is an SQL injection in the proxy's API-key check. The
query that looks up the caller's key put the key text into the SQL instead of passing it as a
parameter. An unauthenticated attacker sends a crafted `Authorization` header to a route such as
`POST /chat/completions` and can read, and possibly change, the proxy's database: the keys and the
provider credentials it manages.

| Fact | Value |
| --- | --- |
| Affected | litellm `>= 1.81.16, < 1.83.7` (PyPI) |
| Fixed in | 1.83.7 |
| Severity | critical (CVSS v4 9.3) |
| Advisory published | 2026-04-20 (GitHub) |
| CISA KEV | added 2026-05-08 |

**KEV** is CISA's Known Exploited Vulnerabilities catalog: advisories with evidence of exploitation
in the wild. A KEV entry is the strongest public signal that a fix cannot wait, which is why this
advisory is the one the migration must remove.

### 3.2 Why not the compromise advisory

The better-known litellm incident is GHSA-5mg7-485q-xm76. On 2026-03-24 litellm 1.82.7 and 1.82.8
were published with a credential stealer by the TeamPCP group, using a PyPI token taken through the
compromised Trivy GitHub Action. That advisory covers only those two releases. A project on any other
release is not affected by it, and a project that installed one of them recovers by pinning a clean
release, which is no code migration. It is no basis for a migration study.

### 3.3 Reachability: why the repositories must run the proxy

An advisory in an installed package matters only if the project's code can reach the vulnerable
path. **Reachability** is that question: does any code path in the project lead to the vulnerable
function?

Version 1 studied nanobot, which pinned litellm 1.82.6 the day of the compromise. OSV lists 33
advisories on 1.82.6, all of them in the proxy server, and nanobot never imports `litellm.proxy`. So
its migration removed advisories nothing could reach. That is why nanobot was dropped.

Both v2 repositories must start the proxy from their own Python code: import under `litellm.proxy`
(for example `litellm.proxy.proxy_server`, `user_api_key_auth`, `ProxyConfig`), or embed or extend
the proxy app. A repository that only deploys the proxy's Docker image from YAML has no Python code
to migrate. At subject creation (T4) the CodeQL rows under `litellm.proxy` are the reachability
evidence for the priority CVE; the SBOM command shows the affected release is installed.

### 3.4 The two units of analysis

Selection criteria (T1):

1. Python; depends directly on `litellm` or `litellm[proxy]`, pinned or resolving to an affected
   release (`>= 1.81.16, < 1.83.7`, never 1.82.7 or 1.82.8) at the chosen base commit.
2. Runs the proxy from Python code (§3.3).
3. Offline-runnable tests for the tests that decide success; permissive licence; not archived; not
   a TimeMachine-bench repository.
4. Builds against the PyPI snapshot of 2026-10-01.
5. Size is measured in call sites into litellm (`|R|`, §4.2). The smaller repository has about
   15–40 sites (nanobot had 26). The bigger one has at least four times as many, ideally spread over
   more files.

| Property (base commit, scope)            | Smaller        | Bigger         |
| ---------------------------------------- | -------------- | -------------- |
| Repository, base commit                  | TBD (T1)       | TBD (T1)       |
| litellm release at base                  | TBD (T1)       | TBD (T1)       |
| `files_total`                            | TBD (T4)       | TBD (T4)       |
| `\|R\|` / `files_in_R` / `api_breadth`   | TBD (T4)       | TBD (T4)       |
| `\|R\|` under `litellm.proxy`            | TBD (T4)       | TBD (T4)       |
| Tests on the untouched environment       | TBD (T4)       | TBD (T4)       |
| Tests in the target environment          | TBD (T4)       | TBD (T4)       |
| Target library (Part B pick)             | TBD (T3)       | TBD (T3)       |

Each subject is one TOML file under `evaluation/case_study/subjects/`; the harness needs no code
change when a subject is swapped. Covariates reported: LOC, `files_total`, `|R|`, `files_in_R`,
`api_breadth`, test count, stars, archive status, licence, and the date of any upstream migration.

### 3.5 Part B: choosing the target, and what the choice brings

The replacement is not chosen by the harnesses. For each repository:

1. Candidate retrieval runs once, with DeepSeek V4 Flash (T3). It ranks candidate targets: newer
   litellm releases and other libraries, with API coverage, security features and a score. Every
   candidate its gate dropped is listed with the reason.
2. The user picks the target library by hand from that list. One pick per repository.
3. For that one pick, Part B records:
   - **Is CVE-2026-42208 gone?** Fixed (litellm ≥ 1.83.7) or absent (another library).
   - **Advisories introduced:** OSV on the pick and its dependencies at the snapshot date.
   - **Their reachability** from the repository's code, judged by reading the call sites.
   - **Breaking changes and API coverage:** what the repository's calls must change into.

Part B is one LLM run and one human pick per repository. It is descriptive and has no repetitions.
The pick decides the kind of migration: a newer litellm makes it a version bump, another library
makes it a substitution (§4.5 reads the two differently).

### 3.6 Contamination control

Fixes and blog posts about CVE-2026-42208 are public since April 2026. If either repository later
migrated upstream, that commit is public too. The model's knowledge cutoff is recorded in
`study.json` (T6). If an upstream migration exists and predates the cutoff, the subject is marked as
potentially contaminated and each run's diff is compared with it for verbatim overlap.

---

## 4. Ground truth without a gold patch

### 4.1 The problem

`prec@1` intersects the agent's diff with a human gold patch. The repositories have none for this
migration, and writing one is the dominant cost of a study. "Tests pass" alone is not enough: a
weak suite makes an incomplete migration look perfect.

### 4.2 The required-edit set `R`

The retrieval half has a mechanical reference. The CodeQL analyzer emits one row per use of a
member of a named library, with file and line range. Run on the pre-migration tree for the outgoing
prefixes, uncapped, it gives:

```
R = { (file, start_line) -> span }   # one site per use of the outgoing library
```

A site is keyed by the line where the use starts. Its span is every line the use covers: a call
with arguments over several lines is one site. Rows that start on the same line (CodeQL reports one
per API node of a statement) are one site. A dotted Python prefix such as `litellm.proxy` queries
the import root `litellm` and keeps only uses whose API path lies under `litellm.proxy`. Only sites
inside the subject's `scope` count.

The agent's diff is parsed with `_extract_edits` in `evaluation/metrics.py` into:

```
A = { (file, line) }        # source lines the agent edited, test tree excluded
```

Both use source-side line numbers on the same pre-migration tree, so no remapping is needed. A site
counts as edited when `A` touches any line of its span. The same `R` and `A` are computed for both
harnesses.

### 4.3 Derived metrics

| Metric                  | Definition                                                                 | Reading                                                       |
| ----------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------- |
| **Call-site recall**    | sites of `R` whose span `A` touches, over `\|R\|`                            | Did the harness touch every site that references the old library? |
| **File recall**         | files of `A` ∩ files of `R`, over files of `R`                             | Coarser view of the same question                             |
| **Missed sites**        | sites of `R` whose span `A` does not touch, as a list                      | The main qualitative artifact per run                         |
| **Off-target edits**    | lines of `A` outside every span of `R`, minus imports and manifest files   | Diagnostic for scope creep, not a penalty (§4.5)              |
| **Manifest recall**     | sites of `R` whose span the manifest covers, over `\|R\|`                    | Pipeline only: what the migrator was shown, against the *uncapped* `R` |
| **Residual references** | Re-run the query on the post-migration tree, plus uses left under a removed import (`measure.dangling_uses`); every hit is a leftover | Detects "tests pass but the migration is incomplete" |

All are implemented as pure functions in `evaluation/case_study/scoring.py` and computed from the
saved files of a run only.

### 4.4 Failure attribution (pipeline)

The pipeline's manifest is built from CodeQL rows and cannot invent sites. A manifest miss has two
possible causes: a blind spot of the query (§4.5), or the caps that keep the manifest inside the
migrator prompt. On the bigger repository the caps may be reached; manifest recall shows it.

Combined with the outcome, this attributes a pipeline run to one stage (RQ3); "high" means manifest
recall ≥ 0.8:

| Manifest recall | Tests                   | Attribution                                                        |
| --------------- | ----------------------- | ------------------------------------------------------------------ |
| low             | fail                    | `manifest`: sites truncated by the caps or invisible to the query  |
| high            | fail                    | `migrator`: sites shown, patch wrong                               |
| high            | pass, residual refs > 0 | `incomplete_weak_suite`: migration incomplete; suite too weak to notice |
| low             | pass                    | `suite_misses_sites`: suite does not cover the missed sites        |
| high            | pass, residual refs = 0 | `none`                                                             |

Gemini CLI gets no manifest, so this table does not apply to it. Its failures are located with the
codebook (§5C.1), call-site recall and the trace: which files it read, edited and tested before it
stopped.

### 4.5 Limitations

`R` is a lower bound on required edits, not the truth. The Python query matches every *use* of a
member through API graphs (constants, subclassing and annotations included). It misses dynamic
imports and library names in configuration, such as a proxy `config.yaml`. Correct edits also fall
outside `R`: imports, manifests, exception handling reshaped around a new API.

So recall against `R` catches gross misses only. Precision against `R` is a diagnostic, not a
score.

For a **version bump** (target: litellm ≥ 1.83.7) the library stays in use, so `R` is the set of
sites *exposed* to the change rather than the set that must change: call-site recall reads as
"share of exposed sites touched", and residual references are exposure, not leftovers. Only for a
**substitution** is a residual reference a leftover and a completeness failure. The scorer applies
this distinction (`score_run`).

---

## 5. Metrics

### A. Correctness

- **Tests pass**: the subject's own full suite passes in the harness's oracle run after the agent
  stops (§8.5). The same oracle run decides for both arms.
- **Migration complete**: substitution → residual references = 0; version bump → no upgraded
  package is still present at its old version in the twin's environment SBOM (falls back to
  residual references when no SBOM could be generated).
- **Test count non-decreasing** (MigrationBench's invariance guard), parsed from pytest output,
  against `reference_tests`.
- **Landed** = all three. Success rates are reported for "tests pass" and "landed" side by side;
  the gap between the two rows is the weak-oracle effect.
- Call-site recall, missed sites, residual references (§4.3).
- **Passing-run check** (hand-coded, §5C.1): every passing run is read once and given two fields.
  For this case it also asks whether the proxy's key check still works after the migration.

### B. Cost — feeds §7

- Wall time per run, per graph node and per orchestrator tool (pipeline), split into LLM latency,
  tool latency and build/test time.
- Tokens in, out, cached and reasoning per LLM call, aggregated per agent and per fixer round.
- USD per run from a dated price list (`prices.toml`, T6), cached input billed at its own rate.
- Iterations to converge (pipeline). Tool-call count (both).

### C. Behaviour

- **Termination reason**, one fixed label per run, recorded by the runner: `success`,
  `pipeline_abort` (the orchestrator stopped on its own), `max_retries` (fixer budget used up),
  `llm_budget` (LLM-call or turn budget used up), `recursion_limit`, `test_timeout`, `llm_timeout`,
  `llm_unavailable` (model provider kept failing or refused), `harness_error`, `infra_fail`. The
  first five are harness outcomes; the last five are infrastructure and are rerun (§10). For Gemini
  CLI, exit 0 is `success` (it stopped on its own; the oracle still decides "tests pass"), the turn
  cap is `llm_budget`, and any other exit is infrastructure.
- **Convergence vs. oscillation.** One failure signature per retry round from the `test_round`
  records of the trace: does the failing-test set shrink, or repeat; is the same patch emitted
  twice. Retry rounds stop after 25 failures (§8.5), so a round's failing set is a sample when more
  than 25 tests fail. Gemini CLI runs tests when it chooses; its test commands are read from its
  `tool_call` records.
- **Agent claim vs. oracle.** The pipeline's last test run (`pipeline_tests_passed`) against the
  harness's full final run (`tests_pass`). A mismatch is reported, not corrected. Gemini CLI makes
  no machine-readable claim.
- **Scope discipline.** Off-target edits; test edits refused by the test-edit rule (both arms).

#### C.1 Failure codebook (fixed before any run is labelled)

Each failed run receives exactly one label and a pointer to the file and line that justify it.
Stored in `labels.jsonl` of the study. Labelled by one annotator, stated as a threat in §11. The
labels apply to both arms unless marked.

| Label                          | Meaning                                                                 |
| ------------------------------ | ----------------------------------------------------------------------- |
| `hallucinated_api`             | The patch calls an API that does not exist in the target library        |
| `incomplete_migration`         | The agent declared it was done while sites remained (`residual_refs > 0`, tests fail) |
| `stopped_early_budget`         | `termination_reason ∈ {max_retries, llm_budget, recursion_limit}` while progress was still being made |
| `stopped_early_decision`       | The agent stopped on its own (pipeline: `pipeline_abort`; CLI: exit 0) while tests failed and progress was still being made |
| `import_only_edit`             | Only import lines were changed                                          |
| `broken_unrelated_code`        | The patch broke code outside `R`                                        |
| `infinite_reformat`            | Iterations rewrite formatting without changing behaviour                |
| `build_or_environment`         | The migrated tree does not build or its environment cannot resolve      |
| `reviewer_misjudgement`        | Pipeline only: the patch reviewer's verdict contradicts the test output or the diff |
| `harness_error`                | The harness, not the agent, failed (rerun; kept only if it recurs)      |

Passing-run check, two fields per passing run: `residual_refs_zero` (from `outcome.json`) and
`real_migration` (yes/no, one line why, from reading `agent.diff`; for example: is the proxy's
key-check path still wired, does streaming still work).

### D. Security

Defined in §6. Always a before-and-after comparison, never an absolute score.

---

## 6. Security metrics

Buckets A–C answer "did the migration land". Security answers "is the dependency graph safer now".
The two meet at one point: **a security gain counts only if the migration landed.**

### 6.1 Definition

```
risk(S)          = per-column score over SBOM S, transitives included  (§6.2)
potential_gain   = risk(S_source) − risk(S_twin)
realised_gain    = potential_gain × 1[ landed ]                        (§5A)
```

`S_source` and `S_twin` are lists of the packages actually installed, not of manifests:
environment-based SBOMs are the reliable kind (Zhou et al. 2025). The subject's `sbom_command`
installs the tree into a fresh virtualenv in the test image and prints `pip list`. It runs once on
the base commit without the setup patch (the environment before the developer's change) and once
on the migrated tree. Without an `sbom_command` the harness falls back to `trivy fs`, which reads
only lock files. The `purl` on each component is the lookup key.

### 6.2 What is compared

Each column is reported three times: source, twin, delta. Columns are never collapsed into one
number.

| Column                           | Definition                                                             | Note                                                                                   |
| -------------------------------- | ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| **Vulnerability exposure**       | vuln count, CVSS sum, summed EPSS, KEV hits                            | Summed EPSS reads as an expected exploit count                                         |
| **Target CVE eliminated**        | boolean: CVE-2026-42208 is absent from `S_twin` (`target_cve`)         | If it is still there nothing else matters                                              |
| **Introduced vulnerabilities**   | `vulns(S_twin) \ vulns(S_source)`                                      | Reported separately, never netted against eliminated ones                              |
| **Shared vulnerabilities**       | advisories affecting both `S_source` and `S_twin`                      | A twin that shares the vulnerable component offers no independence                    |
| **Attack surface**               | transitive component count                                             | A weak proxy, stated as such                                                           |

### 6.3 Reporting

Each run lands in a 2 × 2 grid: _migration landed_ × _priority CVE eliminated_. The "safer but
broken" cell is the cost of security and the result to look for.

### 6.4 Limits

- **Frozen snapshot.** Every OSV, EPSS and KEV answer is served from the snapshot store in replay
  mode for all runs of a study; the snapshot id is the pull date.
- **Reachability by hand, and only for two kinds of advisory.** The priority CVE's reachability is
  established per repository from the CodeQL rows under `litellm.proxy` (§3.3). Introduced
  advisories of the pick are judged by hand in Part B (§3.5). Every other column counts advisories
  whether or not they are reachable, so `risk` is an upper bound on exposure, the mirror of `R`
  being a lower bound.
- **Diversity by package identity misses forks and renames.**
- **No aggregate risk number is externally validated in the literature.** All columns are
  descriptive.

---

## 7. Cost — the RQ2 deliverable

Every run emits a structured trace. Every plot is computed from that trace and the run's
`outcome.json`, and nothing else.

### 7.1 What is recorded

For the pipeline, `evaluation/case_study/trace.py` hands one LangChain callback handler to
`run_pipeline`; the orchestrator adds it to the callback list it passes to every subagent, so no
agent knows it is traced. For Gemini CLI, `gemini_cli.py` writes the same record types from the
CLI's stream and telemetry: one `llm_call` per model response, one `tool_call` per tool use. Record
types in `trace.jsonl`:

```
llm_call:   run_id, call_id, node, iteration, step, started_at, latency_ms, ok,
            served_model, tokens_in, tokens_out, tokens_cached, tokens_reasoning, tokens_total
tool_call:  run_id, call_id, node, iteration, step, started_at, latency_ms, ok, tool_name,
            input_chars, output_chars        # includes the orchestrator's run_* tools
node_span:  run_id, call_id, node, iteration, step, started_at, latency_ms, ok
            # pipeline: the two graph nodes, baseline_tests and deep_orchestrator
test_round: run_id, iteration, started_at, passed, total_tests, failed_tests,
            collection_errors, failure_kind, summary, output_tail
            # pipeline: one per test run after an approved patch
```

Tokens come from the provider's usage report on every response, never from text length.
`served_model` comes from the response metadata. `node` is the agent that made the call
(`migration_orchestrator`, `web-search-agent`, `fixer-agent`, `patch-reviewer-agent`, or the one
Gemini CLI agent). Prompt and response text of every pipeline call go to `messages/<call_id>.json`,
redacted; the CLI's session logs are kept in the run folder.

Per run, `run.json` records identity and outcome: `run_id, subject, rep, tier, migration_kind,
ecosystem, model, snapshot_id, files_total, r_size, files_in_r, api_breadth, started_at,
finished_at, wall_time_s, iterations, test_rounds, termination_reason, abort_reason,
budget_exceeded, llm_calls, pipeline_tests_passed, oracle_wall_time_s, oracle_timed_out, error`.

### 7.2 The plots

Each run is one point. The benchmark point (`evaluation/case_study/benchmark_point.py`, one
TimeMachine-bench task through the same harness) is the reference for what the pipeline was tuned on.

| #  | Plot                                                                                   | Answers                                                    |
| -- | -------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| P1 | cost vs. `\|R\|`: benchmark point, smaller, bigger                                    | RQ2: how cost grows with the size of the migration         |
| P4 | stacked bars per agent, per run                                                       | RQ2: which agent spends the tokens                         |
| P5 | iterations per run (pipeline)                                                          | RQ4                                                        |
| P6 | tokens per call site in `R`                                                            | RQ2, normalised by the size of the migration               |
| P8 | success rate, "tests pass" and "landed" side by side, Wilson intervals                 | RQ1                                                        |

`analysis.py` runs once per study, so once per arm (§8.1). The arm comparison for RQ5 (§8.4) puts
the two studies' `runs.csv` side by side. `analysis.py` also draws P2, P3 and P7; with three
x-values they are shown for completeness and not read as curves.

Repetitions are never averaged away. Each run is a point. The median is overlaid.

### 7.3 Computation

```bash
uv run python -m evaluation.case_study.analysis --study evaluation/results/case_study/<study>
```

writes `runs.csv`, `llm_calls.csv`, `summary.json` and `figures/P1…P8.png`, so every number in the
write-up can be regenerated from the run folders.

---

## 8. Experimental design and statistics

### 8.1 The run matrix

Two factors, fully crossed: the harness and the repository.

| Harness                 | Smaller repo | Bigger repo | Study id (T7)  |
| ----------------------- | ------------ | ----------- | -------------- |
| Multi-agent pipeline    | 3 runs       | 3 runs      | `v2-pipeline`  |
| Gemini CLI 0.63.0       | 3 runs       | 3 runs      | `v2-geminicli` |

That is 12 measured runs. Both arms use **gemini-3.8-flash** through the same API key. One study per
arm, because `study.json` freezes the harness (`--harness pipeline|gemini-cli`) and refuses a run
of the other arm.

### 8.2 The two arms

**Multi-agent pipeline.** The orchestrator plans the migration and hands work to three subagents:
web search, fixer and patch reviewer. It gets the CodeQL manifest of call sites, the SBOM diff and
the test command. Budget: at most **500 LLM calls** over all agents and **20 fixer rounds**. Run with
`--reasoning default`: Gemini sent malformed tool calls with reasoning on (see `CHANGELOG.md`).

**Gemini CLI**, pinned at 0.63.0, run headless and unattended (`gemini -p <task> --yolo`). It gets
the same facts the orchestrator is told (`_substitution_task`), the scope, the test command, the end
of the baseline output and the test-edit rule. It gets nothing the pipeline's agents compute: no
manifest, no web research. Those are the parts the comparison tests. Budget: **500 turns**
(`model.maxSessionTurns`). In a headless session one turn is one model request, so this matches the
pipeline's 500 LLM calls. Further settings:

- **Single agent:** `experimental.enableAgents` is off, so the CLI cannot start subagents.
- **No instruction files:** 0.63.0 always loads every `GEMINI.md` it finds in the tree, and no
  setting stops it. Smoke run S2 showed a canary `GEMINI.md` being obeyed. So each subject's setup
  patch removes agent instruction files (`GEMINI.md`, `AGENTS.md`, `CLAUDE.md`, `.cursor/`,
  `.claude/`, `.agents/`), and the harness refuses to start the CLI while a `GEMINI.md` is present.
- **Same test-edit rule after the run:** the CLI can edit any file. After it exits, every changed
  test file goes through the pipeline's `TestEditGate`. Oracle-safe edits stay; the rest are
  restored and recorded.

### 8.3 Why Gemini CLI as the single-agent harness

The comparison needs one model in both arms. The pipeline runs on Gemini, so the single-agent
harness must run Gemini well. Gemini CLI runs Gemini natively, as Google ships it: its prompts and
tool format are built for that model. Claude Code, the obvious alternative, would need a gateway
that translates its requests for a non-Claude model, and Anthropic's documentation states that
routing Claude Code to non-Claude models through any gateway is not supported
([Claude Code docs: LLM gateways](https://code.claude.com/docs/en/llm-gateway)). An unsupported
translation layer would be a confound of its own. The cost of this choice is a threat in §11: the
CLI is tuned for its model, the pipeline is not.

### 8.4 RQ5: reading the hypothesis

Per repository, the two arms are compared on median tokens per run and on the number of landed runs
out of 3. The hypothesis is read per repository:

- **supported** when the pipeline's median tokens are higher *and* it lands more runs than the CLI;
- **contradicted** when the CLI lands as many runs or more for the same or fewer tokens;
- **mixed** otherwise, reported as such with the numbers.

With 3 runs per cell this is a description of these runs, not a test. No p-values.

### 8.5 Held fixed, and who decides "tests pass"

**Held fixed, enforced by `study.json`.** Model, provider, harness, Gemini CLI version, per-agent
temperature, `max_retries`, the orchestrator's budget (LLM calls, fixer rounds) and the CLI's turn
cap, the agents' limits (`agent_limits`), the retry-round early stop (`round_maxfail`), prompts
(hashed), manifest caps, snapshot id, tier thresholds, pipeline git SHA. The runner refuses any run
whose values differ.

**Tests pass = the harness's oracle run.** The pipeline's retry rounds stop after 25 failures, to
save time on slow suites. That shortened run is the pipeline's signal, not the measurement. After
either harness stops, the harness runs the full suite once on the migrated tree, and that result is
"tests pass" in every table.

### 8.6 Repetitions and statistics

**Why 3 runs per cell.** The harnesses are nondeterministic even at temperature 0 (Ouyang et al.
2025), so one run per cell carries no information. The nanobot pilots 2–4, in the same setup, used
214, 374 and 500 LLM calls, and two of the three landed. Runs of one configuration on one repository
differ that much. Three runs show that spread at a cost the 12-run matrix can afford; five would
not fit both arms and both repositories.

**Statistics per cell**, with `n` = 3 runs and `c` successes, for "tests pass" and "landed":

```
pass@1  = c / n                                   # main number
pass^k  ≈ p^k,  p = c/n                           # all k succeed; reliability (Yao et al. 2024)
Wilson 95 % interval on pass@1                     # never the normal approximation (Bowyer et al. 2025)
```

With `n` = 3 the Wilson interval is wide; it is shown so that nobody reads a 2-of-3 as 67 %. The
benchmark's `pass@1` (one run over 100 tasks) and the case study's (`n` runs over one repository)
have different denominators; this is stated wherever they appear together.

---

## 9. Instrumentation

All items below are implemented in `evaluation/case_study/` and the pipeline changes it relies on;
see the module README for the file layout.

| Need                                                                  | Where                                                          | Serves        |
| --------------------------------------------------------------------- | -------------------------------------------------------------- | ------------- |
| Token and latency recording per LLM call, per agent, per fixer round  | `trace.py`; `main.run_pipeline(callbacks=)` → `configurable.study_callbacks` | §7 |
| The single-agent arm, its trace and its test-edit check              | `gemini_cli.py`, `gemini_cli/Dockerfile`; `run.py --harness`   | §8.2          |
| Retry history                                                         | `test_round` records of the trace, `test_round<k>.txt`         | RQ4           |
| Final test verdict independent of the harness                         | `runner.CaseStudyRunner._oracle_run`, `final_tests.txt`        | §5A           |
| Scope and dotted prefixes for the pipeline's own scan                 | `MigrationSpec.scan_paths`; `utils.code_retrieval.PrefixSelector` | §4.2       |
| Frozen configuration and journal                                      | `study.py`                                                     | §8, §10       |
| Uncapped `R`, `A`, set algebra, attribution                           | `measure.py`, `scoring.py`                                     | §4            |
| SBOMs of both trees and the security deltas                           | `security.py`, reusing the OSV / EPSS / KEV services           | §6            |
| Frozen web and changelog lookups for the migrator                     | `tools.knowledge.configure`, `tools.search_backend.RecordedSearchBackend` | §8 |
| Tables, statistics, figures                                           | `analysis.py`                                                  | §7, §8        |

Still manual: Part B's reachability judgement, the labels of §5C.1 and the passing-run check.

---

## 10. Protocol

Task ids refer to `CASE_STUDY_TASKS.md`.

1. **Choose the repositories** (T1): criteria of §3.4; the user approves the pair.
2. **Part B** (T3): candidate retrieval once per repository; the user picks the target.
3. **Build the subjects** (T4): subject file, image, setup patch (dependency change plus removal of
   instruction files), SBOM pair. Record `files_total`, `|R|` with `run --measure-only`. Confirm
   the suite is green on the untouched environment (`reference_tests`) and the baseline fails in
   the target environment.
4. **Pilot** (T6): one run per cell, four in all, with `--snapshot-mode record`. Fix infrastructure
   only; every change gets a `CHANGELOG.md` line with its evidence. Systematic early stopping seen
   in a pilot is a design flaw to fix *before* the freeze, not after.
5. **Freeze** (T6): write `prices.toml`, record the model cutoff, tag `case-study-v2-freeze`. The
   first measured run writes `study.json`. From here nothing changes.
6. **Measured runs** (T7): 12 runs, `--snapshot-mode replay` with the pilot's snapshot id, fully
   autonomous (rules below).
7. **Label** (T8) failed runs with the codebook; check passing runs; write `labels.jsonl`.
8. **Analysis** (T8): write the chapter from `runs.csv`, `figures/`, `labels.jsonl` and
   `journal.jsonl` only. One run per repository is narrated from its trace as a qualitative
   walkthrough.

### Operating rules during the study

The harnesses are the object of study. The researcher observes and records. A failed run is data,
not a problem to fix. This is how tool evaluations such as SWE-bench, MigrationBench and
TimeMachine-bench operate, and it is what makes the cost numbers attributable to the harness.

- **No reprompting, no hints, no manual edits** during a measured run. The harness's own loop is the
  only retry.
- **Nothing changes after the freeze**: prompts, caps, model, CLI version, `max_retries`, snapshot.
  The `study.json` check enforces this. If a change is unavoidable, a new study id is created and
  all cells of that arm are rerun.
- **Infrastructure failures are rerun, harness failures are not.** Infrastructure means: Docker
  or network errors, a harness bug, a host timeout (`termination_reason ∈ {test_timeout,
  llm_timeout, llm_unavailable, harness_error, infra_fail}`). "The agent did not manage to migrate"
  is never infrastructure. Reruns go through `--rerun REASON`, which writes the journal line.
- **Study journal** `journal.jsonl`: one line per event, with timestamp, subject, what happened,
  what was done, why. This is the chain of evidence a reader can follow from raw files to each
  claim.

### Optional assisted phase

Learn how far from success a harness was, and what kind of help unblocks it. Reported separately
from the autonomous results; never counted in the cost numbers.

- One failed run per repository is continued from its last state with human hints.
- Hints come from a fixed menu: point to a file, point to an API document, correct a wrong
  assumption. The researcher never writes code.
- At most three hints per run. Each hint is logged in `assisted/<run_id>.jsonl` with its text, the
  iteration it was given at, and tokens before and after.

---

## 11. Threats to validity

- **Construct.** "Tests pass" is not "migration correct". Mitigated by residual references,
  call-site recall, the landed/tests-pass split, and the passing-run check. Test suites detect only
  about half of injected faults in the best available study, so this ceiling is stated.
- **Internal: nondeterminism.** Mitigated by three runs per cell and reported as dispersion. Three
  runs are few; the Wilson intervals show how few. Hosted models change under a stable name (Sallou
  et al. 2024): the served model id and every run's timestamp are recorded.
- **Internal: `R` is a lower bound** (§4.5), and it misses proxy configuration in YAML.
- **One model.** Both arms run gemini-3.8-flash. The comparison says how two harnesses use this
  model; another model could rank them differently.
- **Gemini CLI is tuned for Gemini models.** Its prompts and tool format are built for the model it
  runs, while the pipeline was tuned on Nemotron 3 Super and Gemini Flash-Lite models. This favours
  the CLI. It is the price of avoiding an unsupported translation layer (§8.3).
- **Unequal starting facts, by design.** The pipeline gets a CodeQL manifest and web research; the
  CLI gets neither. That difference is what RQ5 measures, not a confound, but a reader comparing
  token counts must keep it in mind.
- **CVE reachability.** The priority CVE is reachable only through the proxy's key check. CodeQL
  rows under `litellm.proxy` show that the repository imports the proxy; they do not prove the
  vulnerable query runs in the repository's deployment. Reachability of introduced advisories is a
  hand judgement (§3.5).
- **The replacement is chosen by hand.** Candidate retrieval proposes; the user picks (§3.5). The
  study measures the migration half of the pipeline against the CLI on that pick. It says nothing
  about whether the pipeline would have picked the same target.
- **External.** One case, two repositories, one model. Findings describe how the two harnesses
  handled this migration; nothing is claimed beyond it.
- **The run starts in the target environment.** Each subject's setup patch is the developer's
  dependency change, so the baseline in the image fails where the old library is gone. "Test count
  not decreasing" is measured against `reference_tests`.
- **Contamination.** Fixes for the CVE are public since April 2026, and an upstream migration may
  exist. The model cutoff is recorded and diffs are checked for overlap (§3.6).
- **Test edits.** Where tests import litellm, the run allows harness-only test edits. Both arms are
  held to the same rule; the CLI's edits are checked after the run rather than refused during it.
- **Researcher bias, single annotator.** The failure codebook is fixed before labelling, each label
  points to its evidence, and the coded data is published. There is no second annotator, so no
  inter-rater agreement can be reported; this is the main limitation of §5C.
- **Security construct.** `risk` counts unreachable advisories and no aggregate score is validated.
  Mitigated by the frozen snapshot and by reporting columns separately (§6.4).
- **LLM use in the research process.** LLM assistance was used to draft harness code and this
  document; all code is tested and all claims in the chapter are derived from the saved artifacts.

---

## 12. Related work and what is new

Recent benchmarks run coding-agent harnesses on dependency work, but on version upgrades or on
whole-stack rewrites:

- **SWE-Chain** (Lam et al. 2026) chains real release-to-release upgrades of the same Python
  package and runs them through Claude Code, Codex and OpenCode. No task replaces a library with
  another, and no single- vs. multi-agent comparison is made.
- **DEPBENCH** (Luo et al. 2026, "Update from Hell") has 203 dependency-upgrade tasks from five
  ecosystems, built from merged update pull requests, where the upgrade hides code-level breakage.
- **FreshBrew** (May et al. 2025) upgrades 228 Maven projects from JDK 8 to 17 and 21, with a
  CodeAct agent on several models against OpenRewrite.
- **SWE Refactor Bench** (Hong et al. 2026) asks Codex and Claude Code for 20 whole-repository stack
  migrations: language, framework, platform and build toolchain. Its framework tasks (for example
  Flask → Starlette) replace the framework an application is organised around. None is motivated by
  a vulnerability.
- MigrationBench and TimeMachine-bench evaluate single systems on Java 8 upgrades and Python
  version bumps; MigrateLib is a tool for Python library migration, not a harness comparison.

**The claim, narrowed.** We found no prior evaluation of agent harnesses on a dependency
*substitution* forced by a known-exploited vulnerability, where the replaced library is one part of
the application rather than its framework, scored against the repository's own tests, and with a
multi-agent pipeline compared with a single-agent harness on the same model. If the Part B pick for
a repository is a newer litellm, that repository is a version bump and the claim rests on the other
one.

---

## 13. Open decisions

1. **Repositories.** Pending T1 and the user's approval.
2. **Targets.** Pending T3 and the user's pick per repository.
3. **Prices and model cutoff.** Recorded in T6 before the freeze.
4. **Differential testing.** _Out._ The ceiling is test-pass, call-site recall and residual
   references.

Decided on 2026-10-11 (`CASE_STUDY_TASKS.md`, "Context"): embedded single case, CVE-2026-42208 as
the priority vulnerability, nanobot dropped, Gemini CLI as the single-agent arm, gemini-3.8-flash
for both arms, 3 runs per cell, 500 calls / 20 fixer rounds and 500 turns.

---

## 14. References

Methodology
- Runeson, P., Höst, M. (2009). Guidelines for conducting and reporting case study research in
  software engineering. *Empirical Software Engineering* 14(2). doi:10.1007/s10664-008-9102-8
- Wohlin, C. (2021). Case study research in software engineering — it is a case, and it is a
  study, but is it a case study? *Information and Software Technology* 133:106514.
- Rico, S. (2024). Insights towards better case study reporting in software engineering.
  WSESE@ICSE. arXiv:2402.08411
- Baltes, S. et al. (2025). Guidelines for empirical studies in software engineering involving
  large language models. *Empirical Software Engineering* (accepted). arXiv:2508.15503
- Sallou, J., Durieux, T., Panichella, A. (2024). Breaking the silence: the threats of using LLMs
  in software engineering. ICSE-NIER. arXiv:2312.08055
- Ouyang, S., Zhang, J. M., Harman, M., Wang, M. (2025). An empirical study of the non-determinism
  of ChatGPT in code generation. *ACM TOSEM* 34(2). arXiv:2308.02828
- Williams, D. et al. (2026). Empirical and sustainability aspects of software engineering research
  in the era of large language models. ICSE-NIER. arXiv:2510.26538

Agent evaluation and statistics
- Kapoor, S., Stroebl, B., Siegel, Z. S., Nadgir, N., Narayanan, A. (2024). AI agents that matter.
  arXiv:2407.01502
- Yao, S., Shinn, N., Razavi, P., Narasimhan, K. (2024). τ-bench. arXiv:2406.12045 (pass^k)
- Miller, E. (2024). Adding error bars to evals. arXiv:2411.00640
- Bowyer, S., Aitchison, L., Ivanova, D. R. (2025). Don't use the CLT in LLM evals with fewer than
  a few hundred datapoints. ICML. arXiv:2503.01747
- Chen, M. et al. (2021). Evaluating large language models trained on code. arXiv:2107.03374
  (pass@k estimator)

Agent harnesses on dependency and stack migrations
- Lam, M. H., Wang, C., Liu, H., Xiao, J., Li, H., Huang, J., Zhuo, T. Y., Lyu, M. R. (2026).
  SWE-Chain: benchmarking coding agents on chained release-level package upgrades.
  arXiv:2605.14415. https://arxiv.org/html/2605.14415v1
- Luo, Z., He, R., Gao, P., Kang, Y., Lin, Z., Ma, M., Lin, Q., Rajmohan, S., Tian, Y. (2026).
  Update from Hell: can coding agents survive hidden breakage in dependency upgrades? (DEPBENCH).
  arXiv:2608.30300. https://arxiv.org/abs/2608.30300
- May, V., Misra, D., Luo, Y., Sridhar, A., Gehring, J., Soares Ribeiro Junior, S. (2025).
  FreshBrew: a benchmark for evaluating AI agents on Java code migration. arXiv:2510.04852.
  https://arxiv.org/html/2510.04852v2
- Hong, D. et al. (2026). SWE Refactor Bench: can coding agents complete a long-horizon,
  whole-repository stack migration? arXiv:2608.23564. https://arxiv.org/html/2608.23564
- Anthropic. Claude Code documentation: other LLM gateways.
  https://code.claude.com/docs/en/llm-gateway (accessed 2026-10-11)

Failure analysis
- Cemri, M. et al. (2025). Why do multi-agent LLM systems fail? NeurIPS D&B. arXiv:2503.13657
- Zhu, K. et al. (2025). Where LLM agents fail and how they can learn from failures.
  arXiv:2509.25370
- Understanding code agent behaviour: an empirical study of success and failure trajectories
  (ICSE 2026). arXiv:2511.00197
- Aleithan, R. et al. (2024). SWE-Bench+: enhanced coding benchmark for LLMs. arXiv:2410.06992
- OpenAI (2024). Introducing SWE-bench Verified.

Migration
- Liu, L. et al. (2025). MigrationBench: repository-level code migration benchmark from Java 8.
  arXiv:2505.09569
- Fujii, R., Morishita, M., Yano, K., Suzuki, J. (2026). TimeMachine-bench. EACL. arXiv:2601.22597
- Ziftci, C. et al. (2025). Migrating code at scale with LLMs at Google. FSE Industry.
  arXiv:2504.09691
- Islam, M. et al. (2026). MigrateLib: a tool for end-to-end Python library migration.
  arXiv:2510.08810
- Liu, J., Xia, C. S., Wang, Y., Zhang, L. (2023). Is your code generated by ChatGPT really
  correct? NeurIPS. arXiv:2305.01210

Vulnerability
- GitHub Advisory Database. GHSA-r75f-5x8p-qvmc (CVE-2026-42208): LiteLLM has SQL injection in
  proxy API key verification. https://github.com/advisories/GHSA-r75f-5x8p-qvmc
- GitHub Advisory Database. GHSA-5mg7-485q-xm76: two LiteLLM versions published containing
  credential harvesting malware. https://github.com/advisories/GHSA-5mg7-485q-xm76
- CISA. Known Exploited Vulnerabilities catalog (CVE-2026-42208 added 2026-05-08).
  https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json

Contamination and security
- Jain, N. et al. (2025). LiveCodeBench. ICLR. arXiv:2403.07974
- Riddell, M., Ni, A., Cohan, A. (2024). Quantifying contamination in evaluating code generation
  capabilities of language models. arXiv:2403.04811
- Zhou, L., Dacier, M., Konstantinou, C. (2025). A reality check on SBOM-based vulnerability
  management. arXiv:2511.20313
- Jacobs, J. et al. (2021). Exploit Prediction Scoring System (EPSS). *ACM DTRAP*.
  doi:10.1145/3436242
- Wang, C. et al. (2026). Correct code, vulnerable dependencies: a large scale measurement study of
  LLM-specified library versions. arXiv:2605.06279
