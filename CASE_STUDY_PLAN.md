# Case Study Plan — Behavioral and Cost Evaluation of the Migration Pipeline

This plan describes a second evaluation, next to the TimeMachine-bench runner in `evaluation/`.
It runs the pipeline on two or three real repositories that are harder than a benchmark task.
It measures how the pipeline behaves and what it costs as repositories get larger and more code
has to change.

The candidate-retrieval stage and the code retriever are treated as finished. This plan uses their
outputs (CodeQL occurrences, the security scorer, the snapshot store) and does not change them.

The harness that executes this plan is `evaluation/case_study/`; its README explains the setting
and how to operate it. Status: **protocol v1, frozen at the git tag named in §10 step 4**. Open
decisions are listed in §12.

---

## 0. What kind of study this is

In Runeson and Höst's terms this is a **multiple-case small-scale evaluation** of a tool, not a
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

The case studies are a different experiment with a different metric set. They are not the
benchmark on other repositories.

---

## 2. Research questions

| ID      | Question                                                                            | Primary metrics                                            |
| ------- | ----------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| **RQ1** | How do time and tokens scale with repository size and with required edits `\|R\|`?   | wall time, tokens per agent, tokens per call site (§7)     |
| **RQ2** | How do cost and success change with the difficulty tier, and does the migration kind explain what the tier does not? | same, per tier and per `migration_kind` (§3, §7) |
| **RQ3** | When the pipeline fails, where does it fail — manifest, migrator, or test oracle?   | manifest recall vs. call-site recall vs. outcome (§4.4)    |
| **RQ4** | Do retries make progress, or repeat the same failure?                              | failure signature per iteration, termination reason (§5C) |
| **RQ5** | Is the twin safer than the source, and does the gain survive the migration?        | security deltas, gated by success (§6)                     |

RQ1 and RQ2 produce the cost curves and are the centre of the chapter. RQ3 and RQ4 are the
behavioural findings the benchmark cannot produce.

---

## 3. Subjects and difficulty

### 3.1 Difficulty is a measured property of the subject

Difficulty is defined by two numbers measured on the untouched repository before any run:

```
files_total = production source files in the repository     # how big is the code base
|R|         = call sites into the outgoing library           # how much code must change
```

`|R|` is the number of call sites CodeQL reports for the prefixes named in the subject file,
inside the subject's `scope`, with no caps (§4.2). A call site is one use of the library, keyed by
the line where it starts; a call that spans several lines counts once. Two supporting numbers are reported with them: `files_in_R` (how spread
out the change is) and `api_breadth` (distinct members of the outgoing library used).

Three tiers, frozen in `study.json`. The file bounds are multiples of the benchmark median (14
files). The easy call-site bound was first set to 20 and raised to 40 after the candidate search,
so that the chosen easy subject (tweepy, about 35 sites) stays easy. This is reported as a threat
(§11): the tiers are not fully independent of the subjects. A subject falls in the higher tier
when the two numbers disagree.

| Tier   | files_total                | \|R\|      | Example                                          |
| ------ | -------------------------- | ---------- | ------------------------------------------------ |
| easy   | ≤ 70 (5× benchmark median) | ≤ 40       | small library, `requests → httpx`                |
| medium | 71 – 700 (up to 50×)       | 41 – 200   | mid-size service, one framework module changed   |
| hard   | > 700                      | > 200      | large multi-module code base, framework swap     |

The tier is assigned by the harness from the measured numbers (`evaluation/case_study/subject.py`,
`assign_tier`), never by hand. One subject per tier is the target.

### 3.2 Secondary label: migration kind

MigrationBench's classification survives as a **secondary label** on each subject,
`migration_kind`: `version_minimal` (runtime bump only), `version_maximal` (runtime plus every
dependency to its latest major), `substitution` (library replaced). It is a covariate and the
marker shape in the plots, not an axis. RQ2 asks whether it explains variation the tier does not.

### 3.3 Subject definition

Everything subject-specific lives in one TOML file under `evaluation/case_study/subjects/`; the
harness needs no code change when a subject is swapped. One file = one repository + one migration.
A repository studied under two migrations gets two files sharing `repo_url`.

```toml
id = "cs1"
repo_url = "…"
base_commit = "…"
ecosystem = "maven"                  # "pypi" | "maven"

[migration]
migration_type = "version"           # "version" | "substitution"   (what the pipeline receives)
migration_kind = "version_minimal"   # secondary label
outgoing = ["javax.servlet"]         # CodeQL prefixes that define R
sbom_source = "…"                    # the two SBOMs whose diff is the migration
sbom_target = "…"

[context]                            # covariates, never read by the pipeline
stars = 2
archived = true
license = "…"
real_migration_commit = ""           # empty if the project never did this migration itself
real_migration_date = ""

[build]
dockerfile = "…"                     # image in which the tests run
workdir = "/app"
test_command = "mvn -q -o verify"
test_timeout_s = 900                 # a timeout is an infrastructure failure and is rerun
```

Covariates per subject, all reported: LOC, `files_total`, `|R|`, `files_in_R`, `api_breadth`, test
count, coverage of `R` where a coverage command exists, stars, archive status, licence, and whether
the real upstream migration commit exists and its date (§3.5).

### 3.4 Selection criteria

1. One subject per tier (§3.1); if two land in the same tier, prefer the one that balances
   `migration_kind` across the study.
2. A test suite that runs offline. Without it the pipeline has no signal.
3. Permissive licence. Buildable in a sealed container.
4. Not one of the 1,145 TimeMachine-bench repositories. The exclusion list is generated from the
   three JSONL splits under `benchmark/timemachine-bench/benchmark/data/v1/`.
5. No external service (database, running server) needed by the tests that gate success.

Chosen subjects (2026-10-04), to be measured with CodeQL before the freeze (§10 step 1). What
each one is and the threats of each migration are in `evaluation/case_study/README.md`
("The three subjects").

| Subject  | Migration                           | Ecosystem | Expected tier | migration_kind | Base commit |
| -------- | ----------------------------------- | --------- | ------------- | -------------- | ----------- |
| `tweepy/tweepy`     | `requests` → `httpx`                | pypi | easy   | substitution | `c1978d6` |
| `certbot/certbot`   | pyOpenSSL `crypto` → `cryptography` | pypi | medium | substitution | `725c64d` (v2.9.0) |
| `zenml-io/zenml`    | FastAPI → Django-ninja (`zen_server/`) | pypi | hard | substitution | `cc064f1` |

Candidates considered and set aside: bender and quaerite (log4j 1 → SLF4J), Apache Avro (Jackson
1 → 2; 254 sites, lands in hard), Keystone (Flask → Django), MLflow (Flask → FastAPI), JupyterHub
(Tornado → FastAPI), Prefect (FastAPI, larger than ZenML), Flexget, gspread.

### 3.5 Contamination control

Popular repositories with well-documented migrations may be memorised. Two facts are recorded per
subject and reported next to the results: whether the project's real upstream migration commit
exists publicly and its date, and the model's knowledge-cutoff date (`study.json`). A subject whose
real migration predates the cutoff is marked as potentially contaminated. Low-star or archived
subjects are the control: a gap between them and popular subjects not explained by the tier is a
finding; no gap strengthens the generality claim.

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
manifest inside the migrator prompt. For a hard-tier subject `|R|` will exceed the caps by a wide
margin, so manifest recall measures how much scale costs before a single line is generated. It is
plotted against `|R|` in §7 (P7).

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

- **Tests pass**: the subject's own full suite passes in the harness's oracle run after the pipeline stops (§8).
- **Migration complete**: substitution → residual references = 0; version bump → no upgraded
  package is still present at its old version in the twin's environment SBOM (falls back to
  residual references when no SBOM could be generated).
- **Test count non-decreasing** (MigrationBench's invariance guard), parsed from pytest or
  Surefire output.
- **Landed** = all three. Success rates are reported for "tests pass" and "landed" side by side;
  the gap between the two rows is the weak-oracle effect.
- Call-site recall, missed sites, residual references (§4.3).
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

`S_source` and `S_twin` are generated from the built trees with Trivy (CycloneDX), not from
manifests. Environment-based SBOMs are the reliable kind (Zhou et al. 2025). The `purl` on each
component is the lookup key.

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

## 7. Cost curves — the RQ1 / RQ2 deliverable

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

Per run, `run.json` records identity and outcome: `run_id, subject, rep, tier, migration_kind,
ecosystem, model, snapshot_id, files_total, r_size, files_in_r, api_breadth, started_at,
finished_at, wall_time_s, iterations, test_rounds, termination_reason, abort_reason,
budget_exceeded, llm_calls, pipeline_tests_passed, oracle_wall_time_s, oracle_timed_out, error`.

### 7.2 The x-axes

| Axis             | Variable                 | Values across the study                                  |
| ---------------- | ------------------------ | -------------------------------------------------------- |
| Repository size  | `files_total`            | benchmark point · one subject per tier                   |
| Required edits   | `r_size`, `files_in_r`   | benchmark point · measured per subject at study start    |
| Difficulty tier  | ordinal                  | easy → medium → hard                                     |

One benchmark task, run through the same harness (`evaluation/case_study/benchmark_point.py`), is
the leftmost point on every axis. Each curve therefore starts at the distribution the pipeline was
tuned on.

### 7.3 The plots

| #  | Plot                                                                                   | Answers                                                    |
| -- | -------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| P1 | total tokens and wall time vs. `r_size`, log–log, one point per run                    | RQ1: cost vs. required edits                               |
| P2 | same vs. `files_total` and vs. `files_in_r`                                            | RQ1: cost vs. repository size and spread                   |
| P3 | tokens and wall time vs. tier, marker = `migration_kind`, median bar per tier          | RQ2: cost of difficulty                                    |
| P4 | stacked bars per agent (orchestrator / web search / fixer / patch reviewer), per run  | where the cost goes as scale grows                         |
| P5 | iterations to converge vs. tier                                                        | RQ2 and RQ4                                                |
| P6 | tokens per call site in `R` vs. `r_size`                                               | sub- or super-linear scaling, normalised                   |
| P7 | manifest recall vs. `r_size`, with the cap as a vertical line                          | RQ3: what truncation costs before generation starts        |
| P8 | success rate vs. tier, "tests pass" and "landed" side by side, Wilson intervals        | the effectiveness side of the same curves                  |

Repetitions are never averaged away. Each run is a point. The median is overlaid.

### 7.4 Computation

```bash
uv run python -m evaluation.case_study.analysis --study evaluation/results/case_study/<study>
```

writes `runs.csv`, `llm_calls.csv`, `summary.json` and `figures/P1…P8.png`, so every number in the
write-up can be regenerated from the run folders.

---

## 8. Experimental design and statistics

**Factors.** Subject, one per tier (§3.1); `migration_kind` as a covariate. Three to four cells.

**Repetitions.** `n` = 3–5 runs per subject, mandatory. The pipeline is nondeterministic even at
temperature 0 (Ouyang et al. 2025), so one run per cell carries no information. Prefer 5 where
affordable (§10 step 5).

**Held fixed, enforced.** Model, provider, per-agent temperature (all four agents at 0.1),
`max_retries`, the orchestrator's budget (LLM calls, fixer rounds), the agents' limits
(`agent_limits`: output caps off and recursion limits lifted for the case study, so the budget is
the only bound), the retry-round early stop (`round_maxfail`), prompts (hashed), manifest caps, snapshot id, tier thresholds, pipeline git SHA.

**Tests pass = the harness's oracle run.** The pipeline's retry rounds stop after 25 failures, to
save time on slow suites (ZenML: 12 minutes per full run). That shortened run is the pipeline's
signal, not the measurement. After the pipeline stops, the harness runs the full suite once on the
migrated tree, and that result is "tests pass" in every table. The runner writes them to `study.json` on the first run and refuses
any later run whose values differ.

**Statistics per subject**, with `n` runs and `c` successes, computed for "tests pass" and "landed":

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

**Analysis.** With three subjects this is a multiple-case evaluation, not a controlled experiment.
Report per-case results and cross-case patterns. No p-values.

---

## 9. Instrumentation

All items below are implemented in `evaluation/case_study/` and the pipeline changes it relies on;
see the module README for the file layout.

| Need                                                                  | Where                                                          | Serves        |
| --------------------------------------------------------------------- | -------------------------------------------------------------- | ------------- |
| Token and latency recording per LLM call, per agent, per fixer round  | `trace.py`; `main.run_pipeline(callbacks=)` → `configurable.study_callbacks` | §7 |
| Retry history                                                         | `test_round` records of the trace, `test_round<k>.txt`         | RQ4           |
| Final test verdict independent of the pipeline                        | `runner.CaseStudyRunner._oracle_run`, `final_tests.txt`        | §5A           |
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

1. **Fix the tier thresholds** (§3.1). Write the subject files. Measure each with
   `run --measure-only`; the harness assigns the tier. Aim for one subject per tier; if two land in
   the same tier, keep the one that better balances `migration_kind`. Confirm each Java subject is
   green at `base_commit`.
2. **Benchmark point.** Generate it with `benchmark_point.py`, run it once, check every file of the
   run folder exists and `analysis` renders all figures from it.
3. **Record the snapshot** during that run (`--snapshot-mode record`). Switch to `replay`.
4. **Freeze.** Tag the repository; the first study run writes `study.json`. From here nothing
   changes.
5. **Pilot:** easy-tier subject × 3 repetitions. Decide 3 or 5 repetitions from the per-run cost.
   Prefer 5 where affordable: with `n = 5` the exact `pass@3` and `pass^3` carry information.
   Systematic early stopping seen in the pilot is a design flaw to fix *before* the freeze, not
   after.
6. **Full run** over all subjects, fully autonomous (rules below).
7. **Label** failed runs with the codebook; check passing runs; write `labels.jsonl`.
8. **Optional assisted phase** (rules below), reported in its own section.
9. **Analysis.** Write the chapter from `runs.csv`, `figures/`, `labels.jsonl` and `journal.jsonl`
   only.

### Operating rules during the study

The pipeline is the object of study. The researcher observes and records. A failed run is data,
not a problem to fix. This is how tool evaluations such as SWE-bench, MigrationBench and
TimeMachine-bench operate, and it is what makes the cost curves attributable to the pipeline.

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
separately from the autonomous results; never a point on the cost curves.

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
- **External.** Three subjects. Findings are patterns, not population estimates. The cost curves
  have three or four points per axis and are read as such.
- **Hand-picked replacement bundles.** Which libraries go and which replace them together
  (tweepy: `requests` + `requests-oauthlib` → `httpx` + `oauthlib`) is chosen by hand and stated to
  the orchestrator. The pipeline cannot yet derive such bundles; that is future work.
- **The run starts in the target environment.** Each subject's setup patch is the developer's
  dependency change, so the baseline in the image fails where the old library is gone. "Test count not
  decreasing" is measured against the passed tests on the untouched environment (`reference_tests`).
- **Tier thresholds set after seeing candidates.** The easy call-site bound was raised from 20 to
  40 after the candidate search so tweepy stays easy. The tiers order the three subjects; they are
  not an independent scale. The raw `files_total` and `|R|` are reported so readers can apply
  their own cut.
- **Contamination.** Model cutoff and real-migration dates recorded per subject (§3.5); the
  archived low-star subject is the control.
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

1. **Which three subjects.** Decided after measuring the candidates of §3.4 (protocol step 1).
2. **Is candidate retrieval in the loop?** _Recommended: no._ Feed each migration a fixed target,
   so cost and failure are attributable to one pipeline.
3. **Differential testing?** _Recommended: out._ The ceiling for v1 is test-pass, call-site recall
   and residual references.
4. **Repetitions.** 3 or 5, decided from the pilot's per-run cost.
5. **Manifest caps at scale.** Keep the defaults, so P7 measures their cost honestly, or raise them
   for the hard subject and lose the comparison? _Recommended: keep, and add one cell with raised
   caps if budget allows._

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
