# Case-study harness

This module runs the migration pipeline on a few real repositories, several times each, and saves
everything needed to explain what it cost and why it failed. It is the second evaluation next to the
TimeMachine-bench runner in `evaluation/`. The research design lives in `CASE_STUDY_PLAN.md` at the
repository root; this file explains the setting and how to operate the harness.

## 1. What this harness does

One subject is one repository plus one migration. The harness clones the repository, measures it,
runs the pipeline `n` times with nothing changed between runs, and writes one folder per run. A
run folder holds the trace of every LLM and tool call, every state update of the graph, the diff,
the manifest the migrator saw, the test output of every iteration, two CodeQL passes and the
scores. A failed run is a data point, not a problem to fix.

## 2. The setting

**Difficulty is measured, not declared.** Two numbers define it:

```
files_total = production source files in the repository   (how big is the code base)
|R|         = call sites into the outgoing library         (how much code must change)
```

Both come from the untouched tree. `|R|` is the number of `(file, line)` pairs CodeQL reports for
the prefixes named in the subject file, with no caps. Three tiers; the higher tier wins when the two
numbers disagree. The thresholds are frozen in `study.json` and default to multiples of the
TimeMachine-bench medians (14 files, 2 to 6 call sites):

| Tier   | files_total | \|R\|     |
| ------ | ----------- | --------- |
| easy   | ≤ 70        | ≤ 20      |
| medium | 71 – 700    | 21 – 200  |
| hard   | > 700       | > 200     |

**Secondary label.** Each subject also carries `migration_kind`: `version_minimal` (runtime bump
only), `version_maximal` (runtime plus every dependency to its latest major) or `substitution`
(library replaced). It is reported as a covariate and drawn as the marker shape in the plots. It is
not an axis.

**Design.** One subject per tier is the target. Each subject runs 3 to 5 times. Held fixed for the
whole study: model, provider, per-node temperature, prompts, retry cap, manifest caps, snapshot of
external lookups, tier thresholds. The runner refuses to start when any of these differs from the
frozen `study.json`.

## 3. What is measured

| Group | Metrics | Defined in |
| ----- | ------- | ---------- |
| Success | tests pass; migration complete (no residual reference, or old version gone); test count not decreasing; `landed` = all three | `CASE_STUDY_PLAN.md` §5A |
| Localisation | call-site recall `|A ∩ R| / |R|`, file recall, missed sites, off-target edits | §4.3 |
| Retrieval | manifest recall against the uncapped `R` | §4.3, §4.4 |
| Completeness | residual references: CodeQL hits on the migrated tree | §4.3 |
| Cost | tokens in / out / cached / reasoning per call, per node, per iteration; wall time per node; USD from `prices.toml` | §7 |
| Retry behaviour | iterations, termination reason, per-iteration test output | §5C, RQ4 |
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
    spec   = MigrationSpec(ecosystem, sbom_diff, test_command, test_timeout_s, scan_prefixes=outgoing)
    outcome = run_pipeline(spec, callbacks=[trace], on_update=save_state_update)
    R_post = codeql(target, ...)                                            # residual references
    sboms  = trivy(source), trivy(target)                                    # if trivy is installed
    outcome.json = score(R_pre, R_post, agent.diff, manifest, tests, sboms)
    run.json     = identity, timestamps, termination_reason, iterations
```

Nothing in the graph knows it is being traced. The trace handler is passed once through the
LangGraph config and attributes every call to the outermost graph node by walking the callback
parent chain, so calls made inside the migrator's own agent graph are reported under
`migrate_code`, not `model`.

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
outgoing = ["javax.servlet"]        # CodeQL prefixes that define R: import roots (pypi) or package prefixes (maven)
sbom_source = "cs1/sbom_source.json"   # CycloneDX; SBOMDiff.compute(source, target) is the migration
sbom_target = "cs1/sbom_target.json"
source_library = ""                 # substitution only
target_library = ""                 # substitution only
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
                             wall_time_s, iterations, termination_reason, error
    trace.jsonl              llm_call / tool_call / node_span records with tokens and latency
    messages/<call_id>.json  prompt and response of every LLM call, secrets redacted
    state_updates.jsonl      every LangGraph state update, in order (the retry history)
    baseline_tests.txt       test output before migration
    test_output_iter<i>.txt  test output after iteration i
    manifest.json            what the migrator was shown, repo-relative
    agent.diff               git diff HEAD of the migrated tree
    R_pre.csv  R_post.csv    CodeQL rows before and after; R_post = residual references
    sbom_source.json  sbom_twin.json   Trivy CycloneDX SBOMs of both trees (when trivy is installed)
    outcome.json             scores of §3 plus the security delta
    error.txt                traceback, only when the harness or pipeline raised
```

`termination_reason` is one of `success`, `validator_abort`, `max_retries`, `recursion_limit`,
`test_timeout`, `llm_timeout`, `harness_error`, `infra_fail`. The first four are pipeline outcomes.
The last four are infrastructure and are rerun.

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
| `runner.py` | `CaseStudyRunner`: checkout, image, spec, pipeline with trace, artifacts, `termination_reason` |
| `run.py` | CLI; builds and verifies the study configuration |
| `analysis.py` | pass@1, pass@k, pass^k, Wilson; `runs.csv`, `llm_calls.csv`, `summary.json`, figures |
| `benchmark_point.py` | one TimeMachine-bench task → subject file with SBOMs, Dockerfile and setup patches |

Pipeline changes that the harness relies on: `MigrationSpec.ecosystem`, `test_timeout_s` and
`scan_prefixes`; `main.run_pipeline(callbacks=, on_update=)`; `utils/source_paths.py` shared by the
executor guard, `apply_diff` and the CodeQL row filter; `tools.knowledge.configure` and
`tools.search_backend.RecordedSearchBackend` for frozen lookups.
