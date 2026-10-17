# Case Study Plan — Behavioral and Cost Evaluation of the Migration Pipeline

This plan describes a second evaluation, next to the TimeMachine-bench runner in `evaluation/`.
It runs the pipeline on one real repository, HKUDS/nanobot, on a migration that a supply-chain
attack forced on its maintainers in March 2026. It measures whether the pipeline lands that
migration, what it costs, and where it fails.

The candidate-retrieval stage and the code retriever are treated as finished. This plan uses their
outputs (CodeQL occurrences, the security scorer, the snapshot store) and does not change them.

The harness that executes this plan is `evaluation/case_study/`; its README explains the setting
and how to operate it. Status: **protocol v1, frozen at the git tag named in §10 step 4**. Open
decisions are listed in §12.

---

## 0. What kind of study this is

In Runeson and Höst's terms this is a **single-case small-scale evaluation** of a tool, not a
case study of a real-life phenomenon in its context: the researcher selects the repositories,
runs their own pipeline on them and observes. Wohlin (2021) found that about half of the papers
labelled "case study" do not meet the definition; this chapter uses the label "case study" for
readability and states the qualification here. What the design does keep from case-study
methodology: a protocol written and frozen before the runs, rich per-subject context, a chain of
evidence from raw files to every claim, and a report of validity threats in all four categories.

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

It cannot answer three questions:

1. **What does scale cost?** Every task sits in the smallest stratum on every axis. Nothing
   measures tokens and time as repositories and call-site counts grow.
2. **What happens on harder migrations?** The benchmark has single-library bumps only. Framework
   substitutions and multi-module upgrades are out of reach. No runnable substitution benchmark
   exists.
3. **Where do failures come from?** A failed run yields `all_passed = False` and nothing else. The
   benchmark has no metric that separates a retrieval miss from a wrong patch or a weak test suite.

The case study is a different experiment with a different metric set. It is not the benchmark on
another repository.

---

## 2. Research questions

| ID      | Question                                                                            | Primary metrics                                            |
| ------- | ----------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| **RQ1** | Does the pipeline land a real substitution that a supply-chain incident forced?     | success (oracle and no regression), landed, call-site recall, residual references; diff against the maintainers' migration (§5A) |
| **RQ2** | What does one such migration cost, and which agent spends it?                       | wall time, tokens per agent and per fixer round, tokens per call site (§7) |
| **RQ3** | When the pipeline fails, where does it fail — manifest, migrator, or test oracle?   | manifest recall vs. call-site recall vs. outcome (§4.4)    |
| **RQ4** | Do retries make progress, or repeat the same failure?                              | failure signature per iteration, termination reason (§5C) |
| **RQ5** | Is the twin safer than the source, and does the gain survive the migration?        | security deltas, gated by success (§6)                     |

RQ1 and RQ2 are the centre of the chapter. RQ3 and RQ4 are the behavioural findings the benchmark
cannot produce.

---

## 3. The subject

### 3.1 Why one subject

The first design ran three subjects, one per difficulty tier, to draw cost curves. On 2026-10-10
it was cut to one. A single migration studied in depth, with repetitions and a human reference,
says more about how the pipeline behaves than three migrations studied thinly. The cost of the
choice is stated in §11: nothing here generalises beyond this migration.

### 3.2 HKUDS/nanobot, litellm → openai + anthropic

[nanobot](https://github.com/HKUDS/nanobot) is a personal AI assistant framework, MIT, about 49k
stars. Its LLM layer went through `litellm`, a library that wraps many model providers behind one
call (`litellm.acompletion`). On 2026-03-24 litellm 1.82.7 and 1.82.8 were published with a
credential stealer by the TeamPCP group, using a token stolen through the compromised Trivy GitHub
Action (GHSA-5mg7-485q-xm76, MAL-2026-2144). The same day nanobot pinned `litellm<=1.82.6`
(commit `38ce054`, the base commit of this study). The next upstream commit, `3dfdab704e`, replaced
litellm with the official `openai` and `anthropic` SDKs: 18 files, +1,014 / −1,258 lines. That
commit is the human reference for RQ1.

| Property                         | Value (base commit, scope `nanobot/`)                          |
| -------------------------------- | -------------------------------------------------------------- |
| `files_total`                    | 74                                                             |
| `\|R\|` / `files_in_R` / `api_breadth` | 26 / 3 / 19                                            |
| Tests on the untouched environment | 595 passed, 1 deselected (environment drift, see README)    |
| Tests in the target environment  | collection fails: `No module named 'litellm'`                  |
| Test files that import litellm   | 6 (run uses `test_edit_policy = "harness_only"`)               |

The pipeline starts after the developer's dependency change (`setup.patch`): `litellm` removed,
`anthropic` added. `openai` was already a direct dependency. The tier the harness assigns
(`medium`, from `files_total` > 70) is recorded for comparison with the benchmark only.

### 3.3 Subject definition

Everything subject-specific lives in one TOML file under `evaluation/case_study/subjects/`; the
harness needs no code change when the subject is swapped. The fields are documented in
`evaluation/case_study/README.md` (§5). Covariates reported: LOC, `files_total`, `|R|`,
`files_in_R`, `api_breadth`, test count, stars, archive status, licence, and the date of the real
upstream migration (§3.5).

### 3.4 How the subject was chosen

A search on 2026-10-10 covered supply-chain incidents and CVEs from 2025 to October 2026 that
touched PyPI or Maven Central. Findings that shaped the choice:

- The Shai-Hulud worm (September and November 2025) hit npm only. Its one Maven trace is an
  automatic mvnpm rebuild of a compromised npm package, with no Java API behind it. The 2026 waves
  (litellm, lightning, mistralai, durabletask and others) reached PyPI.
- Most compromises are fixed by pinning a clean release, which is no code migration. litellm stood
  out because maintainers of real projects replaced it outright, and one of them published the
  migration as a single commit.
- No 2025–2026 Maven incident or CVE called for a meaningful Java code change.

Criteria: a real, dated reason to migrate; a human reference migration; an offline test suite;
permissive licence; not a TimeMachine-bench repository. Candidates set aside:
SWE-agent/mini-swe-agent (same swap, but litellm's cost table has no target), OpenXbox/xbox-webapi-python
(`ecdsa` → `cryptography`, about 12 uses, a byte-exact signature test), AliRn76/panther
(`python-jose` → PyJWT, about 5 uses), qdrant/quaterion (pytorch-lightning 1 → 2, Python < 3.11).
The earlier subjects tweepy, certbot and ZenML were dropped with the move to one subject.

**The replacement was not chosen by the pipeline.** Candidate retrieval run on nanobot for
`litellm 1.82.6` ranked only newer litellm releases. It found `openai` and `anthropic`, but its gate
dropped them with API coverage 0.00, because nanobot's litellm calls have no same-named member in
either SDK. The study uses the maintainers' choice and reports the gate drop as a finding about the
retrieval stage (§12).

### 3.5 Contamination control

The upstream migration is public since 2026-03-24. The model's knowledge cutoff is recorded in
`study.json` (required for a measured run); if it is later than that date, the subject is marked as
potentially contaminated, and the agent's diff is compared with `3dfdab704e` for verbatim overlap.
No agent can read the upstream fix from the repository: the tree it gets is a fresh repository with
one commit (the base commit plus the setup patches), and the pipeline's file tools refuse `.git`.

---

## 4. Ground truth without a gold patch

### 4.1 The problem

`prec@1` intersects the agent's diff with a human gold patch. None of the subjects has one for the
migration studied, and writing one is the dominant cost of the study. "Tests pass" alone is not
enough: a weak suite makes an incomplete migration look perfect.

### 4.2 The required-edit set `R`

The retrieval half has a mechanical reference. The CodeQL analyzer emits one row per use of a
member of a named library, with file and line range, for both Python and Java. Run on the
pre-migration tree for the outgoing prefixes, uncapped, it gives:

```
R = { (file, start_line) -> span }   # one site per use of the outgoing library
```

A site is keyed by the line where the use starts. Its span is every line the use covers: a route
decorator with arguments spans several lines but is one site. Rows that start on the same line
(CodeQL reports one per API node of a statement) are one site. A dotted Python prefix such as
`OpenSSL.crypto` queries the import root `OpenSSL` and keeps only uses whose API path lies under
`OpenSSL.crypto`. Only sites inside the subject's `scope` count.

The agent's diff is parsed with `_extract_edits` in `evaluation/metrics.py` into:

```
A = { (file, line) }        # source lines the agent edited, test tree excluded
```

Both use source-side line numbers on the same pre-migration tree, so no remapping is needed. A
site counts as edited when `A` touches any line of its span. For
the Java subjects the outgoing "library" is a set of prefixes: `javax.*` plus every dependency
that moves a major version. `R` is the union.

### 4.3 Derived metrics

| Metric                  | Definition                                                                 | Reading                                                       |
| ----------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------- |
| **Call-site recall**    | sites of `R` whose span `A` touches, over `\|R\|`                            | Did the pipeline touch every site that references the old library? |
| **File recall**         | files of `A` ∩ files of `R`, over files of `R`                             | Coarser view of the same question                             |
| **Missed sites**        | sites of `R` whose span `A` does not touch, as a list                      | The main qualitative artifact per case                        |
| **Off-target edits**    | lines of `A` outside every span of `R`, minus imports and manifest files   | Diagnostic for scope creep, not a penalty (§4.5)              |
| **Manifest recall**     | sites of `R` whose span the manifest covers, over `\|R\|`                    | What the migrator was shown, against the *uncapped* `R`       |
| **Residual references** | Re-run the query on the post-migration tree, plus uses left under a removed import (`measure.dangling_uses`, Python); every hit is a leftover | Detects "tests pass but the migration is incomplete"          |

All are implemented as pure functions in `evaluation/case_study/scoring.py` and computed from the
saved files of a run only.

### 4.4 Failure attribution

Retrieval is deterministic. The manifest is built from CodeQL rows and cannot invent sites. A
manifest miss has two possible causes: a blind spot of the query (§4.5), or the caps that keep the
manifest inside the migrator prompt. With `|R|` = 26 the caps are not reached, so a manifest miss
here points at the query.

Combined with the outcome, this attributes a run to one stage (RQ3); "high" means manifest recall
≥ 0.8:

| Manifest recall | Tests                   | Attribution                                                        |
| --------------- | ----------------------- | ------------------------------------------------------------------ |
| low             | fail                    | `manifest`: sites truncated by the caps or invisible to the query  |
| high            | fail                    | `migrator`: sites shown, patch wrong                               |
| high            | pass, residual refs > 0 | `incomplete_weak_suite`: migration incomplete; suite too weak to notice |
| low             | pass                    | `suite_misses_sites`: suite does not cover the missed sites        |
| high            | pass, residual refs = 0 | `none`                                                             |

### 4.5 Limitations

`R` is a lower bound on required edits, not the truth. The Python query matches every *use* of a
member through API graphs (constants, subclassing and annotations included); the Java query
matches calls into the named packages and misses non-call references. Both miss dynamic imports
and library names in configuration. For Java it also misses `pom.xml` coordinates, which are edits
by definition. Correct edits also fall outside `R`: imports, manifests, exception handling reshaped
around a new API.

So recall against `R` catches gross misses only. Precision against `R` is a diagnostic, not a
score.

For a **version bump** the library stays in use, so `R` is the set of sites *exposed* to the
change rather than the set that must change: call-site recall reads as "share of exposed sites
touched", and residual references are exposure, not leftovers. Only for a **substitution** is a
residual reference a leftover and a completeness failure. The scorer applies this distinction
(`score_run`); the plots show both kinds with different markers for that reason.

---

## 5. Metrics

### A. Correctness

- **Success** (decided 2026-10-17): every oracle test passes, with exactly the oracle's node ids
  collected, **and** no regression among the project's tests that never touched the outgoing
  library. "Never touched" means the test file does not reference a source library on the untouched
  tree; "regression" means a node id that passed on the untouched environment (base commit, source
  library installed) no longer passes. The oracle is a set of HTTP-level tests per subject that the
  harness runs outside the agent's tree, as its own pytest process, with a guard against a faked
  target library (`evaluation/case_study/README.md` §4). Without a reference run, success is unknown.
  A subject without an oracle falls back to the full suite passing with a non-decreasing test count.
- **Tests that mock the outgoing library** may be rewritten under `harness_only` (decided
  2026-10-17), but they do not count toward success.
- **Full suite** (secondary column): the subject's whole suite passes in the harness's run.
- **Outgoing removed** (was "migration complete"): substitution → residual references = 0; version
  bump → no upgraded package is still present at its old version in the twin's environment SBOM
  (falls back to residual references when no SBOM could be generated).
- **Landed** = success and outgoing removed. Success, landed and the full suite are reported side
  by side; the gap between success and landed is the incomplete-migration effect.
- Call-site recall over the sites whose line names the library, missed sites, residual references
  (§4.3). Sites CodeQL reaches only through returned values (`.choices`, `.data`) are a covariate
  (`flow_site_recall`).
- **Passing-run check** (hand-coded, §5C.1): every passing run is read once and given two fields.
- Test-suite adequacy as a covariate where a coverage command exists.

### B. Cost — feeds §7

- Wall time per run, per graph node and per orchestrator tool, split into LLM latency, tool latency
  and build/test time.
- Tokens in, out, cached and reasoning per LLM call, aggregated per agent and per fixer round.
- USD per run from a dated price list (`prices.toml`), cached input billed at its own rate.
- Iterations to converge. Tool-call count.

### C. Behaviour

- **Termination reason**, one fixed label per run, recorded by the runner: `success`,
  `pipeline_abort` (the orchestrator stopped on its own), `max_retries` (fixer budget used up),
  `llm_budget` (LLM-call budget used up), `recursion_limit`, `test_timeout`, `llm_timeout`,
  `llm_unavailable` (model provider kept failing or refused), `harness_error`, `infra_fail`. The
  first five are pipeline outcomes; the last five are infrastructure and are rerun (§10).
- **Convergence vs. oscillation.** One failure signature per retry round from the `test_round`
  records of the trace: does the failing-test set shrink, or repeat; is the same patch emitted twice.
  Retry rounds stop after 25 failures (§8), so a round's failing set is a sample when more than 25
  tests fail; the shrinking of that set is still read round by round.
- **Pipeline claim vs. oracle.** The pipeline's last test run (`pipeline_tests_passed`) against the
  harness's full final run (`tests_pass`). A mismatch is reported, not corrected.
- **Scope discipline.** Off-target edits; patches refused by the executor's test-tree guard.

#### C.1 Failure codebook (fixed before any run is labelled)

Each failed run receives exactly one label and a pointer to the file and line that justify it.
Stored in `labels.jsonl` of the study. Labelled by one annotator, stated as a threat in §11.

| Label                          | Meaning                                                                 |
| ------------------------------ | ----------------------------------------------------------------------- |
| `hallucinated_api`             | The patch calls an API that does not exist in the target library        |
| `incomplete_migration`         | The agent declared it was done while sites remained (`residual_refs > 0`, tests fail) |
| `stopped_early_budget`         | `termination_reason ∈ {max_retries, llm_budget, recursion_limit}` while progress was still being made |
| `stopped_early_decision`       | `termination_reason = pipeline_abort` while progress was still being made |
| `import_only_edit`             | Only import lines were changed                                          |
| `broken_unrelated_code`        | The patch broke code outside `R`                                        |
| `infinite_reformat`            | Iterations rewrite formatting without changing behaviour                |
| `build_or_environment`         | The migrated tree does not build or its environment cannot resolve      |
| `reviewer_misjudgement`        | The patch reviewer's verdict contradicts the test output or the diff    |
| `harness_error`                | The harness, not the pipeline, failed (rerun; kept only if it recurs)   |

Passing-run check, two fields per passing run: `residual_refs_zero` (from `outcome.json`) and
`real_migration` (yes/no, one line why, from reading `agent.diff`).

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
installs the tree into a fresh virtualenv in the test image and prints `pip list`; it runs once on
the base commit without the setup patch (the environment before the developer's change) and once
on the migrated tree. For nanobot: 105 packages before, litellm 1.82.6 among them. Without an
`sbom_command` the harness falls back to `trivy fs`, which reads only lock files. The `purl` on
each component is the lookup key.

### 6.2 What is compared

Each column is reported three times: source, twin, delta. Columns are never collapsed into one
number.

| Column                           | Definition                                                             | Note                                                                                   |
| -------------------------------- | ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| **Vulnerability exposure**       | vuln count, CVSS sum, summed EPSS, KEV hits                            | Summed EPSS reads as an expected exploit count                                         |
| **Target CVE eliminated**        | boolean: the advisory that motivated the migration is absent from `S_twin` | If it is still there nothing else matters                                          |
| **Introduced vulnerabilities**   | `vulns(S_twin) \ vulns(S_source)`                                      | Reported separately, never netted against eliminated ones                              |
| **Shared vulnerabilities**       | advisories affecting both `S_source` and `S_twin`                      | The diversity argument: a twin that shares the vulnerable component offers no independence |
| **Attack surface**               | transitive component count                                             | A weak proxy, stated as such                                                           |

### 6.3 Reporting

Each case lands in a 2 × 2 grid: _migration landed_ × _risk reduced_. The "safer but broken" cell
is the cost of security and the result to look for.

### 6.4 Limits

- **Frozen snapshot.** Every OSV, EPSS and KEV answer is served from the snapshot store in replay
  mode for all runs of a study; the snapshot id is the pull date.
- **No reachability.** Transitive CVEs count whether or not the code path is reachable. `risk` is
  an upper bound on exposure, the mirror of `R` being a lower bound.
- **Diversity by package identity misses forks and renames.**
- **No aggregate risk number is externally validated in the literature.** All columns are
  descriptive.

---

## 7. Cost — the RQ2 deliverable

Every run emits a structured trace. Every plot is computed from that trace and the run's
`outcome.json`, and nothing else.

### 7.1 What is recorded

`evaluation/case_study/trace.py` hands one LangChain callback handler to `run_pipeline`; the
orchestrator adds it to the callback list it passes to every subagent, so no agent knows it is
traced. Four record types in `trace.jsonl`:

```
llm_call:   run_id, call_id, node, iteration, step, started_at, latency_ms, ok,
            served_model, tokens_in, tokens_out, tokens_cached, tokens_reasoning, tokens_total
tool_call:  run_id, call_id, node, iteration, step, started_at, latency_ms, ok, tool_name,
            input_chars, output_chars        # includes the orchestrator's run_* tools
node_span:  run_id, call_id, node, iteration, step, started_at, latency_ms, ok
            # the two graph nodes: baseline_tests, deep_orchestrator
test_round: run_id, iteration, started_at, passed, total_tests, failed_tests,
            collection_errors, failure_kind, summary, output_tail
            # one per test run after an approved patch, from run_patch_reviewer's result
```

Tokens come from the provider's `usage_metadata` on every response, never from text length.
`served_model` comes from the response metadata, because the configured `MODEL` is a family name
and the provider may serve a different snapshot. `node` is the agent that made the call, from the
`lc_agent_name` metadata the pipeline sets (`migration_orchestrator`, `web-search-agent`,
`fixer-agent`, `patch-reviewer-agent`), or the graph node outside any agent; `iteration` counts the
orchestrator's `run_fixer` calls so far. Prompt and response text of every call go to
`messages/<call_id>.json`, redacted.

Per run, `run.json` records identity and outcome: `run_id, study_id, harness, subject, rep, tier,
migration_kind, ecosystem, model, snapshot_id, files_total, r_size, files_in_r, api_breadth,
started_at, finished_at, baseline_sha, preflight, wall_time_s, iterations, test_rounds,
termination_reason, infra_reason, abort_reason, budget_exceeded, llm_calls, pipeline_tests_passed,
test_edits, success, landed, oracle_passed, oracle_total, regressions, full_suite_pass,
outgoing_removed, final_tests_wall_time_s, oracle_wall_time_s, oracle_timed_out, error`.

### 7.2 The plots

With one subject there are no cost curves. Each run is one point, and the benchmark point
(`evaluation/case_study/benchmark_point.py`, one TimeMachine-bench task through the same harness)
is the reference for what the pipeline was tuned on.

| #  | Plot                                                                                   | Answers                                                    |
| -- | -------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| P4 | stacked bars per agent (orchestrator / web search / fixer / patch reviewer), per run  | RQ2: which agent spends the tokens                         |
| P5 | iterations per run                                                                     | RQ4                                                        |
| P6 | tokens per call site in `R`, nanobot vs. the benchmark point                           | RQ2, normalised by the size of the migration               |
| P8 | success rate, "success" and "landed" side by side per arm, Wilson intervals            | RQ1                                                        |

`analysis.py` also draws P1–P3 and P7. With two x-values (benchmark point, nanobot) they are shown
for completeness and not read as curves.

Repetitions are never averaged away. Each run is a point. The median is overlaid.

### 7.4 Computation

```bash
uv run python -m evaluation.case_study.analysis --study evaluation/results/case_study/<study>
```

writes `runs.csv`, `llm_calls.csv`, `summary.json` and `figures/P1…P8.png`, so every number in the
write-up can be regenerated from the run folders.

---

## 8. Experimental design and statistics

**Factors.** None varied: one subject, one model, one configuration. The design is repeated runs of
one cell.

**Repetitions.** `n` = 5 runs, mandatory. The pipeline is nondeterministic even at
temperature 0 (Ouyang et al. 2025), so one run per cell carries no information. Prefer 5 where
affordable (§10 step 5).

**Held fixed, enforced.** Model, provider, per-agent temperature (all four agents at 0.1),
`max_retries`, the orchestrator's budget (LLM calls, fixer rounds), the agents' limits
(`agent_limits`: output caps off and recursion limits lifted for the case study, so the budget is
the only bound), the retry-round early stop (`round_maxfail`), prompts (hashed), manifest caps, snapshot id, tier thresholds, pipeline git SHA.

**Success = the harness's runs.** The pipeline's own test runs are its signal, not the measurement.
After the pipeline stops, the harness runs the project's suite and the oracle on the migrated tree,
each in a fresh container, and scores success from those (§5A). Retry rounds run the whole suite
(`round_maxfail` 0) unless a study sets an early stop. The runner writes them to `study.json` on the first run and refuses
any later run whose values differ.

**Statistics per arm and subject**, with `n` runs and `c` successes, computed for "success" and
"landed". Runs that ended for an infrastructure reason are rerun and left out of `n`:

```
pass@1  = c / n                                   # main number
pass@k  ≈ 1 − (1 − p)^k,  p = c/n                 # at least one of k succeeds; practitioner view, secondary
pass^k  ≈ p^k                                     # all k succeed; reliability (Yao et al. 2024)
Wilson 95 % interval on pass@1                     # never the normal approximation (Bowyer et al. 2025)
```

With `n = k` the exact combinatorial forms collapse to 0 or 1, so the estimated forms are used and
labelled as estimates; with `n = 5` the exact `pass@3` and `pass^3` carry information and are
reported too. The benchmark's `pass@1` (one run over 100 tasks) and the case study's (`n` runs over
one subject) have different denominators; this is stated wherever they appear together.

**Analysis.** With one subject this is a single-case evaluation, not a controlled experiment.
Report the runs, their dispersion and the comparison with the human migration. No p-values.

---

## 9. Instrumentation

All items below are implemented in `evaluation/case_study/` and the pipeline changes it relies on;
see the module README for the file layout.

| Need                                                                  | Where                                                          | Serves        |
| --------------------------------------------------------------------- | -------------------------------------------------------------- | ------------- |
| Token and latency recording per LLM call, per agent, per fixer round  | `trace.py`; `main.run_pipeline(callbacks=)` → `configurable.study_callbacks` | §7 |
| Retry history                                                         | `test_round` records of the trace, `test_round<k>.txt`         | RQ4           |
| Final test verdict independent of the pipeline                        | `runner.CaseStudyRunner._final_tests`, `final_tests.txt`, `oracle_tests.txt`, `junit/` | §5A |
| Oracle outside the agent's tree, its guard, the reference run          | `oracle.py`, `oracle_support/`, `<subject>.reference_tests.json` | §5A        |
| No upstream history, environment checked before any LLM call           | `workspace.py`, `preflight.py`                                 | §3.5, §8      |
| Scope and dotted prefixes for the pipeline's own scan                 | `MigrationSpec.scan_paths`; `utils.code_retrieval.PrefixSelector` | §4.2       |
| Frozen configuration and journal                                      | `study.py`                                                     | §8, §10       |
| Language-neutral subjects (PyPI, Maven)                               | `subject.py`; `MigrationSpec.ecosystem`, `scan_prefixes`, `test_timeout_s`; `utils/source_paths.py` | §3 |
| Uncapped `R`, `A`, set algebra, attribution                           | `measure.py`, `scoring.py`                                     | §4            |
| SBOMs of both trees and the security deltas                           | `security.py`, reusing the OSV / EPSS / KEV services           | §6            |
| Frozen web and changelog lookups for the migrator                     | `tools.knowledge.configure`, `tools.search_backend.RecordedSearchBackend` | §8 |
| Tables, statistics, figures                                           | `analysis.py`                                                  | §7, §8        |

Still manual: coverage of `R` (subject-specific command) and the labels of §5C.1.

---

## 10. Protocol

1. **Measure the subject** with `run --measure-only`; record `files_total` and `|R|`. Confirm the
   suite is green on the untouched environment (`reference_tests`).
2. **Benchmark point.** Generate it with `benchmark_point.py`, run it once, check every file of the
   run folder exists and `analysis` renders all figures from it.
3. **Record the snapshot** during that run (`--snapshot-mode record`). Switch to `replay`.
4. **Freeze.** Tag the repository; the first study run writes `study.json`. From here nothing
   changes.
5. **Pilot:** the subject × 1–2 runs, to find pipeline bugs and settle the budget.
   Systematic early stopping seen in the pilot is a design flaw to fix *before* the freeze, not
   after.
6. **Full run:** 5 repetitions, fully autonomous (rules below).
7. **Label** failed runs with the codebook; check passing runs; write `labels.jsonl`.
8. **Optional assisted phase** (rules below), reported in its own section.
9. **Analysis.** Write the chapter from `runs.csv`, `figures/`, `labels.jsonl` and `journal.jsonl`
   only.

### Operating rules during the study

The pipeline is the object of study. The researcher observes and records. A failed run is data,
not a problem to fix. This is how tool evaluations such as SWE-bench, MigrationBench and
TimeMachine-bench operate, and it is what makes the cost numbers attributable to the pipeline.

- **No reprompting, no hints, no manual edits** during a measured run. The pipeline's own retry
  loop is the only retry.
- **Nothing changes after the freeze**: prompts, caps, model, `max_retries`, snapshot. The
  `study.json` check enforces this. If a change is unavoidable, a new study id is created and all
  cells are rerun.
- **Infrastructure failures are rerun, pipeline failures are not.** Infrastructure means: Docker
  or network errors, a harness bug, a host timeout (`termination_reason ∈ {test_timeout,
  llm_timeout, llm_unavailable, harness_error, infra_fail}`). "The pipeline did not manage to migrate" is never
  infrastructure. Reruns go through `--rerun REASON`, which writes the journal line.
- **Study journal** `journal.jsonl`: one line per event, with timestamp, subject, what happened,
  what was done, why. This is the chain of evidence a reader can follow from raw files to each
  claim.

### Optional assisted phase

Learn how far from success the pipeline was, and what kind of help unblocks it. Reported
separately from the autonomous results; never counted in the cost numbers.

- One failed run per subject is continued from its last state with human hints.
- Hints come from a fixed menu: point to a file, point to an API document, correct a wrong
  assumption. The researcher never writes code.
- At most three hints per run. Each hint is logged in `assisted/<run_id>.jsonl` with its text, the
  iteration it was given at, and tokens before and after.
- Headline numbers: hints needed to reach success, or "not reached after three hints".

---

## 11. Threats to validity

- **Construct.** "Tests pass" is not "migration correct". Mitigated by residual references,
  call-site recall, the landed/tests-pass split, and the passing-run check. Test suites detect only
  about half of injected faults in the best available study, so this ceiling is stated.
- **Internal.** `R` is a lower bound (§4.5). Nondeterminism, mitigated by repetitions and reported
  as dispersion. Hosted models change under a stable name (Sallou et al. 2024): the served model id
  and every run's timestamp are recorded.
- **External.** One subject, one migration, one model. Findings describe how the pipeline handled
  this migration; nothing is claimed beyond it.
- **Hand-picked replacement.** litellm → `openai` + `anthropic` is the maintainers' choice, stated to
  the orchestrator. Candidate retrieval did not propose it (§3.4); the study measures the migration
  half of the pipeline only.
- **The run starts in the target environment.** Each subject's setup patch is the developer's
  dependency change, so the baseline in the image fails where the old library is gone. "Test count not
  decreasing" is measured against the passed tests on the untouched environment (`reference_tests`).
- **Contamination.** The maintainers' migration is public since 2026-03-24. The model cutoff is
  recorded and the agent's diff is checked for overlap with it (§3.5).
- **Test edits.** Six test files import litellm, so the run allows harness-only test edits; the
  pipeline reverts any edit to test names, asserts, expected values or skips. Upstream also deleted
  one test file, which the pipeline may not do.
- **Researcher bias, single annotator.** The failure codebook is fixed before labelling, each label
  points to its evidence, and the coded data is published. There is no second annotator, so no
  inter-rater agreement can be reported; this is the main limitation of §5C.
- **Security construct.** `risk` counts unreachable CVEs and no aggregate score is validated.
  Mitigated by the frozen snapshot and by reporting columns separately (§6.4).
- **LLM use in the research process.** LLM assistance was used to draft harness code and this
  document; all code is tested and all claims in the chapter are derived from the saved artifacts.

---

## 12. Open decisions

0. **Model of the final evaluation.** Not chosen yet. The setup is tested with Nemotron 3 Super,
   free on Ollama cloud and OpenRouter (2026-10-05). Whatever is chosen, all repetitions of a subject
   run on one provider; `run.json` records it.

1. **Which subject.** Decided 2026-10-10: nanobot (§3).
2. **Is candidate retrieval in the loop?** Not for v1. It ranked only litellm upgrades for this
   subject (§3.4). Rerun it once the retrieval changes on `recon-pipeline` land, and report whether
   it proposes the maintainers' choice.
3. **Differential testing?** _Recommended: out._ The ceiling for v1 is test-pass, call-site recall
   and residual references.
4. **Repetitions.** 5, unless the pilot's per-run cost rules it out.

---

## 13. References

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
