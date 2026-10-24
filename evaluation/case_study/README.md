# Case-study harness

This module runs a migration agent on a real repository and saves everything needed to explain what the
run cost and why it failed. It is the second evaluation next to the TimeMachine-bench runner in
`evaluation/`. Two arms (the multi-agent pipeline and Gemini CLI as a single agent) migrate two subjects
(dspy and DolphinScheduler), one run per cell. The evaluation is qualitative: each run is read from its
trace, and a failed run is a data point, not a problem to fix.

## 1. The setting

One subject is one repository plus one migration, declared in `subjects/<id>.toml`. The run starts after
the developer has picked the replacement and changed the dependencies: the subject's setup patch records
that change and the image installs the **target** environment. So the code is old, the environment is
new, and the old imports break, as in TimeMachine-bench. The bundle that goes and the bundle that replaces
it are hand-picked (`source_libraries`, `target_libraries`) and stated to the agents.

**Difficulty is measured, not declared.** Both numbers come from the source tree (base commit plus setup
patches): `files_total`, the production source files, and `|R|`, the uses of the outgoing library that
CodeQL reports inside the subject's `scope`, with no caps and only on files git lists. A use is keyed by
the line where it starts. For Java the query also selects annotations, type uses and field accesses,
since each of those lines stops compiling once the dependency is gone. The pipeline's CodeQL step selects
uses with the same `utils.code_retrieval.PrefixSelector`, so the agents are shown the `R` the run is
scored against. The higher tier wins; the file bounds are 5 and 50 times the TimeMachine-bench median
(14 files). `migration_kind` is a covariate, drawn as the marker shape in the plots.

| Tier   | files_total | \|R\|     |
| ------ | ----------- | --------- |
| easy   | ≤ 70        | ≤ 40      |
| medium | 71 – 700    | 41 – 200  |
| hard   | > 700       | > 200     |

**Held fixed.** The first run of a study writes `study.json`; the runner refuses to start when a later
run differs on any field of `StudyConfig.HELD_FIXED` (pipeline git sha, model, provider, sampling, budget
and agent limits, environment profile, snapshot, prompt and subject hashes, tier thresholds, harness and
CLI settings, and a few more).

**The agent profile** (`run.CASE_STUDY_PROFILE`, frozen as `environment_profile`):

- Recursion limits of the four agents lifted out of reach; output capped at 32,768 tokens per call
  (`run.RUNAWAY_OUTPUT_TOKENS`), a guard against a call that loops in hidden reasoning.
- At most 500 LLM calls over all agents and 20 fixer rounds (the benchmark keeps the 100 and 5 of
  `pipeline.toml`). The call that would exceed the cap stops the agent and the run ends `llm_budget`.
- At most 60 calls per fixer round. `run_fixer` is refused once only the reserve for one more patch review
  is left: the dearest review so far (else 15 calls) plus 10.
- The run stops as `no_progress` after 3 test rounds in a row that set no new best on oracle passes,
  suite passes, collection errors or uses of the outgoing library left (`utils/budget_tracker.py`).
- Web search asks `yahoo`, then `duckduckgo`, at most one query every 4 s, and once more after 20 s when
  every engine failed. A lookup times out after 90 s, a model call after 600 s.

All four agents run at temperature 0 and retry a call that fails on the provider's side twice
(`utils.agent_middleware.TransientModelRetry`). `--reasoning on|off|default` sets `LLM_REASONING`: `on`
keeps the model's reasoning between calls, saved in `messages/<call_id>.json`.

## 2. The subjects

| Subject | Migration | Base | Scope | files_total | \|R\| | files_in_R | Tier | Reference passed | Regression set |
| ------- | --------- | ---- | ----- | ----------- | ----- | ---------- | ---- | ---------------- | -------------- |
| `dspy` | litellm to any-llm-sdk 1.12.1 | `a3874e34` | `dspy` | 141 | 29 | 11 | medium | 715 | 641 |
| `dolphinscheduler` | fastjson 1.2.61 to Gson 2.14.0 | `c8ab27ac` | common, api, alert, dao, remote, service | 480 | 135 | 18 | medium | 330 | 323 |

**dspy.** litellm's PyPI releases 1.82.7 and 1.82.8 were trojanised (GHSA-5mg7-485q-xm76) and dspy's range
`litellm>=1.64.0` accepted them; the base is the parent of the commit that pinned litellm. any-llm-sdk is
chosen over `openai` because it keeps multi-provider routing. The oracle is 21 HTTP-level tests against a
local OpenAI-compatible server. Subject details: `subjects/dspy/README.md`.

**DolphinScheduler.** fastjson 1.2.61 is covered by CVE-2022-25845 (untrusted data deserialized past the
AutoType block), reachable over HTTP: `DataSourceController.java:100` passes the `other` request
parameter to `JSON.parseObject` at `DataSourceService.java:529`. The base is the parent of the
developers' own move to Jackson (#2850, finished in `11c4c5832`); the case study migrates to Gson,
candidate retrieval's pick. `alert`, `dao`, `remote` and `service` are in scope because `api` is built on
them and they stop compiling once fastjson is gone. The oracle is a Maven project of 44 tests: 42 compare
the JSON of the call sites by structure, so they hold for any target, and `EnvironmentGuardOracleTest`
fails while a fastjson class loads or Gson is missing. The image (`maven:3.9.9-eclipse-temurin-8`) starts
PostgreSQL and ZooKeeper 3.5.10 for the `common` and `api` tests, without `HttpUtilsTest` and
`OSUtilsTest` (network, host metrics), and reads Google's mirror of Maven Central.

## 3. What is measured

| Group | Metrics | Code |
| ----- | ------- | ---- |
| Success | every oracle test passes, with exactly the node ids of `node_ids.txt` collected, and no test of the regression set fails (`success_basis = "oracle_and_regressions"`). Without an oracle: the full suite passes with no fewer tests than `reference_tests` (`"full_suite"`). Secondary: the full suite passes. `outgoing_removed`: no residual reference (substitution) or no upgraded package left at its old version. `landed` = success, outgoing removed and no target library patch | `scoring.py` |
| Localisation | call-site recall `\|A ∩ R_direct\| / \|R_direct\|` over the sites whose line names the library; flow-derived sites (`.choices`, `.data`) apart as `flow_site_recall`; file recall, missed sites, off-target edits (imports and optional-import guards excluded) | `scoring.py`, `measure.mark_direct` |
| Retrieval | manifest recall against the uncapped `R`; pipeline only | `scoring.py` |
| Completeness | residual references: CodeQL rows on the migrated tree, plus (Python) uses left under a removed import | `measure.py` |
| Cost | tokens in / out / cached / reasoning per call, per agent, per fixer round; wall time per graph node and per orchestrator tool; USD from `prices.toml` | `trace.py`, `analysis.py` |
| Retry behaviour | fixer rounds, test rounds, termination reason, test output of every round | `runner.py` |
| Security | vuln count, CVSS sum, EPSS sum, KEV hits and component count for source and twin; introduced, eliminated, shared; target CVE eliminated; realised gain only when `landed` | `security.py` |
| Attribution | `manifest` / `migrator` / `incomplete_weak_suite` / `suite_misses_sites` / `no_reference` / `none`; the Gemini CLI has no manifest stage, so its failures are `migrator` | `scoring.attribute_failure` |
| Test edits | per arm: accepted, rejected, forbidden, restored by the harness after the run, reasons, one line per verdict | `scoring.test_edit_summary` |
| Target library patches | writes onto the target library's namespace that the migrated production code added. Python: an assignment to an attribute reached through a name bound by importing the library (`any_llm.completion = wrapped`), a `setattr` on such a name, or a `sys.modules` entry under its import roots. Java: a class declared in the library's own package. Writes the untouched tree already had, test files and files outside the scope are left out. Does not enter success, blocks `landed` | `measure.target_library_patches` |

**Call-site recall misses edits made by a type change.** A site counts as edited only when the diff
touches its lines. A call on a variable of the library's type stays valid when only the variable's
declaration moves to the target type, so its line is migrated without being edited. Read call-site
recall together with `residual_refs`.

## 4. How a run works

```
untouched = git archive of base_commit from a full clone           # cached by hash(repo, commit)
source    = untouched + setup patches, one commit                  # cached by hash(repo, commit, patches)
sboms     = sbom_command on untouched and source, when the files are missing
R_pre, measured = codeql(source), recomputed when hash(source, outgoing, scope, query) changes
reference_tests = suite on the untouched environment, by node id   # recomputed when its inputs change
tier      = assign_tier(files_total, |R_pre|, study.tier_thresholds)

for each repetition:
    target = copy(source) without .git; git init; one commit       # no upstream history anywhere
    image  = docker build(subject Dockerfile, context = case_study_support/ + checkout)
    preflight, before any LLM call:
        target libraries installed and importable from their own files, source libraries gone
        one known web search query (pipeline arm only)
        -> either fails: infra_fail, the run stops here
    outcome = run_pipeline(spec) or the Gemini CLI
    restore protected test paths and pytest configuration the agent changed   # both arms
    suite  = run_tests.sh with CASE_STUDY_SKIP_ORACLE=1 -> junit/suite.xml     # fresh container
    oracle = run_oracle.sh -> junit/oracle.xml                                 # fresh container
    R_post = codeql(target); sboms; agent.diff against the baseline commit
    outcome.json = scores; run.json = identity, preflight, termination_reason, test edits
```

A run is also `infra_fail` when the baseline or a final test run times out, or the test environment did
not start (`run_tests.sh` prints `=== the test environment did not start ===` when `run_suite.sh` exits
3). Every test run deletes the untracked files it wrote (`tools/execution.run_tests`), so they do not
reach `agent.diff`.

**The oracle.** A set of tests per subject (`build.oracle_dir`) that judge every call site by what the code
does, not by which library it calls, so they hold for any target. It never enters the agent's tree, so no
agent edit (a conftest that replaces the target library with a fake, say) can reach it.
`oracle.stage_support` copies it into the image at `/opt/case_study/`, and `run_oracle.sh` runs it offline
as its own process (own ini, rootdir and confcutdir; for Maven its own project). In Python an autouse guard
fails a test when a target import root is not loaded from the installed distribution or a source library
is loaded or importable. The oracle passes when the collected node ids equal `node_ids.txt` and every one passed.
`run_tests.sh`, the test command of the agents, runs the oracle and then the project's suite, so every
retry round shows the oracle's failures; the harness scores the two in separate containers. Neither arm
can read the oracle's source: the pipeline's file tools stay in the target tree, and the Gemini CLI's
image deletes it.

**Maven subjects** follow the same contract (`oracle_support/maven/`). The oracle project depends on the
scope modules, which `install.sh` builds from a copy without `src/test`, so a broken test file does not
stop the oracle. The Surefire reports are merged into one junit file and summed into one `Tests run:`
line. CodeQL resolves a call only into a jar Maven can download, so every scan runs on a copy whose root
pom declares the removed libraries again (`utils/maven_scan_copy.py`). A Java test file that still
references the removed library stops its whole module's tests from compiling, so it must be migrated,
under the test-edit gate, for any result without regressions.

**Success and regressions.** `<id>.reference_tests.json` holds the suite's node ids that passed on the
untouched environment (source library installed, same Dockerfile) and the passed tests that reach a
source library (`source_reach.py`): through their own text, a file-level name or fixture whose
definition reaches it, or setup that runs before them, never through production code. The regression set
is the passed node ids outside that list. A run regresses when any of them does not pass on the migrated
tree (failed, error, skipped or not collected). Without a reference run `success` is null, never true.

**Test edits.** The test-edit gate (`graph/test_edit_gate.py`) always refuses `.git`, the subject's
`protected_test_paths` and pytest configuration. `forbid` refuses every test file. `harness_only` lets a
test file be migrated while its asserts, expected values, skips and node ids stay as in the untouched tree
and no harness code stands in for a library or the code under test (`graph/oracle/stand_ins.py`). After
the run the harness restores protected paths and pytest configuration for both arms.

**Tracing.** The orchestrator forwards the trace handler to every subagent, and each call is attributed
to the agent that made it (`lc_agent_name`); `iteration` counts the `run_fixer` calls. The pipeline's own
last test run is only its claim (`pipeline_tests_passed`); the harness's suite and oracle runs decide.

**Early stop in retry rounds** is off by default. `--round-maxfail N` sets `CASE_STUDY_MAXFAIL=N` in retry
rounds only, which the suite passes as `--maxfail` (Surefire: `skipAfterFailureCount`).

## 5. The single-agent arm: Gemini CLI

`--harness gemini-cli` runs Gemini CLI (`@google/gemini-cli@0.63.0`) instead of the orchestrator, on the
same subject, model and scoring (`gemini_cli.GeminiCliHarness`, plugged in as `RunnerSettings.pipeline`).
It runs `gemini -p <task> --yolo --sandbox=false` in a container of the subject image plus the CLI,
without `/opt/case_study/oracle`. Its test command is a wrapper that runs no test itself: the harness
(`TestRequestService`) checks the changed test files with the same `TestEditGate` and runs the pipeline's
round test command in a fresh subject container that has the oracle. Exit 0 is `success`, exit 53 (turn
cap) `llm_budget`, a timeout `cli_timeout`. Any other exit, a `GEMINI.md` in the target (the CLI would
obey it) or an excluded tool in the declared tools is a `harness_error`.

- **The task** (`render_task`): the replacement as the orchestrator gets it, the scope, the wrapper test
  command, the end of the baseline output and the test-edit rule. Not the CodeQL manifest or the web
  research: those are the pipeline parts the comparison tests.
- **Settings**: 500 session turns (one model request each, as the pipeline's 500 calls); `invoke_agent`,
  `activate_skill` and `enter_plan_mode` excluded; temperature 0 and 32,768 output tokens, also on
  retries; local telemetry on. Google search, `web_fetch` and the shell stay. The CLI's shell tool still
  denies some commands on its own; each run counts them as `shell_refusals`.
- **Calls and tokens** come from the session log for the main agent and from the telemetry for helper
  calls; the sampling each request used is read from the telemetry.
- **Test edits.** After the run every changed test file goes through the gate: oracle-safe edits stay,
  the rest are restored. There is no manifest, and `pipeline_tests_passed` is always false.

## 6. How to add a subject

Create `subjects/<id>.toml`. Paths are relative to the subject file.

```toml
id = "cs1"                          # lowercase; used in result paths
repo_url = "https://github.com/acme/app"
base_commit = "…"                   # full SHA
ecosystem = "maven"                 # "pypi" | "maven"

[migration]
migration_type = "substitution"     # "version" | "substitution"
migration_kind = "substitution"     # version_minimal | version_maximal | substitution
outgoing = ["com.alibaba.fastjson"] # CodeQL prefixes that define R: import roots or Java packages
scope = []                          # repo-relative dirs R and residuals count in; [] = everything
sbom_source = "cs1/sbom_source.json"   # git-ignored; written with sbom_command when missing
sbom_target = "cs1/sbom_target.json"
source_libraries = []               # substitution: what goes (pip names or group:artifact)
target_libraries = []               # substitution: what replaces it
test_edit_policy = "forbid"         # or "harness_only"
protected_test_paths = []           # repo-relative paths no agent may write
target_cve = ""
# [context]: covariates for the write-up (stars, license, real_migration_commit, ...)

[build]
dockerfile = "cs1/Dockerfile"
workdir = "/app"                    # where the checkout is mounted
test_command = "sh /opt/case_study/run_tests.sh"
test_timeout_s = 900                # a timeout is an infrastructure failure
network = "bridge"                  # "bridge" | "host" | "none"; "host" reaches the PyPI proxy
reference_tests = 0                 # passed tests on the untouched environment
setup_patches = []                  # git apply -p0, before anything runs
oracle_dir = "cs1/oracle"           # optional; without it success falls back to the full suite
test_root = ""                      # dir the suite runs in; junit node ids are relative to it
sbom_command = ""                   # prints `pip list --format json` or `mvn dependency:tree`; empty: trivy fs
```

The Dockerfile (templates: `subjects/dspy/Dockerfile`, `subjects/dolphinscheduler/Dockerfile`) does
`COPY case_study_support/ /opt/case_study/` and writes `install.sh` and `run_suite.sh` there; the suite
honours `CASE_STUDY_MAXFAIL`, writes `$CASE_STUDY_JUNIT_DIR/suite.xml` and exits 3 when its environment
cannot start. The checkout folder is `<owner>__<repo>`. Remove agent instruction files (`AGENTS.md`,
`GEMINI.md`, ...) in a setup patch. The study hashes every file the subject references except the SBOMs.

## 7. How to run

Runs go through the `case-study` compose service, so the agents, CodeQL 2.27.0, git and Trivy 0.75.0 run
in a container that sees only this repository. The repository is mounted at its host path because the
harness hands checkout paths to `docker run -v` on the host's Docker daemon; test containers run next to
the harness container. Model and provider come from `.env` (`MODEL`, `LLM_PROVIDER`).

```bash
docker compose up -d pypi-timemachine
export GIT_COMMON_DIR=$(cd "$(git rev-parse --git-common-dir)" && pwd)   # only from a git worktree
docker compose run --rm --no-deps case-study --study s1 --subject evaluation/case_study/subjects/dspy.toml \
    --reps 1 --reasoning default --model-cutoff 2026-03
```

The service runs `python -m evaluation.case_study.run`, so the commands below take the same arguments
after `case-study`. A measured run needs `--model-cutoff` (or `MODEL_KNOWLEDGE_CUTOFF`); a pipeline tree
with uncommitted changes needs `--allow-dirty`, which saves the diff as `pipeline_dirty-<sha>.diff` and
freezes its hash.

```bash
# measure a subject and print its tier
uv run python -m evaluation.case_study.run --study s1 --subject dspy --measure-only
# one pipeline run (the first run of a study freezes study.json)
uv run python -m evaluation.case_study.run --study s1 --subject dspy --reps 1 --model-cutoff 2026-03
# the Gemini CLI arm, in a study of its own
uv run python -m evaluation.case_study.run --study s1-cli --subject dspy --reps 1 --model-cutoff 2026-03 --harness gemini-cli
# redo repetition 1 after an infrastructure failure; the reason goes to the journal
uv run python -m evaluation.case_study.run --study s1 --subject dspy --reps 1 --start-rep 1 --model-cutoff 2026-03 --rerun "docker daemon restarted"
# tables and figures
uv run python -m evaluation.case_study.analysis --study evaluation/results/case_study/s1
```

Other options: `--snapshot-mode record|replay|live`, `--snapshot-id`, `--max-retries`, `--round-maxfail`,
`--price-list`, the tier thresholds `--files-easy-max`, `--files-medium-max`, `--r-easy-max`,
`--r-medium-max`, `--max-turns` and `--cli-timeout-s` (default 10,800 s) for the Gemini CLI, and
`--max-llm-calls` for smoke runs. An existing repetition is skipped unless `--rerun` is given. Two studies
can run at once, since the study id is part of every workspace path, image tag and container label.

## 8. The run folder

```
evaluation/results/case_study/<study>/
  study.json  journal.jsonl  pipeline_dirty-<sha>.diff
  prices.toml  labels.jsonl                         you write these
  runs.csv  llm_calls.csv  summary.json  figures/    written by the analysis
  <subject>/rep<k>/
    run.json                 identity, preflight, termination_reason, infra_reason, test edits, success,
                             landed, oracle counts, regressions, LLM calls, timings, harness_metadata
    outcome.json             the scores of §3 plus the security delta
    trace.jsonl  messages/<call_id>.json  state_updates.jsonl     every LLM and tool call, secrets redacted
    baseline_tests.txt  test_round<k>.txt  final_tests.txt  oracle_tests.txt  junit/
    manifest.json  agent.diff  R_pre.csv  R_post.csv  R_dangling.csv  sbom_source.json  sbom_twin.json
    error.txt                only when the harness or the agent raised
    gemini_cli/              CLI arm: task, settings, policy, stream, telemetry, session logs
```

`termination_reason` is `success`, `pipeline_abort` (the orchestrator stopped on its own), `max_retries`,
`llm_budget`, `no_progress`, `cli_timeout` or `recursion_limit` (outcomes of the arm), or `test_timeout`,
`llm_timeout`, `llm_unavailable`, `harness_error` or `infra_fail` (infrastructure,
`analysis.INFRA_REASONS`: rerun, never in a rate).

`analysis.py` writes `runs.csv`, `llm_calls.csv`, `summary.json` (per arm and subject: rates over the
runs that are not infrastructure, cost medians, attribution counts) and the figures P1 to P8.

## 9. Operating rules

- **No reprompting, no hints, no manual edits during a measured run.** A run that stopped early is
  scored as it stands.
- **Nothing changes after the freeze.** If a change is unavoidable, start a new study id and rerun every
  cell.
- **Infrastructure failures are rerun, agent failures are not.** Infrastructure means Docker or network
  errors, a harness bug, a host timeout. Every rerun goes through `--rerun REASON`.
- **Label after all runs are done.** A failed run gets one label from the codebook plus a pointer to the
  evidence file. A passing run gets a two-field check: residual references zero, and a real migration
  (yes or no, and why). One annotator, stated as a threat.

| Label | Meaning |
| ----- | ------- |
| `hallucinated_api` | The patch calls an API that does not exist in the target library |
| `incomplete_migration` | The agent declared it was done while sites remained (`residual_refs > 0`, tests fail) |
| `stopped_early_budget` | `termination_reason` is `max_retries`, `llm_budget` or `recursion_limit` while progress was still being made |
| `stopped_early_decision` | `termination_reason = pipeline_abort` while progress was still being made |
| `import_only_edit` | Only import lines were changed |
| `broken_unrelated_code` | The patch broke code outside `R` |
| `infinite_reformat` | Iterations rewrite formatting without changing behaviour |
| `build_or_environment` | The migrated tree does not build or its environment cannot resolve |
| `reviewer_misjudgement` | The patch reviewer's verdict contradicts the test output or the diff |
| `harness_error` | The harness, not the agent, failed (rerun; kept only if it recurs) |

## Module layout

| File | Responsibility |
| ---- | -------------- |
| `run.py` | CLI, the agent profile, builds and verifies the study configuration |
| `subject.py` | `Subject` model and TOML loader, cache keys, `SubjectMeasurement`, `TierThresholds`, `assign_tier` |
| `study.py` | `StudyConfig`, `freeze_or_verify`, prompt and subject hashes, git state, `Journal` |
| `workspace.py` | hash-keyed untouched and source trees, one-commit agent trees, `agent_diff`, `restore_harness_files` |
| `runner.py` | `CaseStudyRunner`: measurement and reference run, image, preflight, agent with trace, final test runs, artifacts, `termination_reason` |
| `preflight.py` | environment check in the image and the web search probe |
| `oracle.py` | staging the oracle into the build context, junit to node ids, `score_oracle`, `ReferenceTests` |
| `oracle_support/` | shipped into the image: environment check, oracle guard, run scripts; `maven/` for Maven subjects |
| `source_reach.py` | which reference tests reach a source library (Python and Java) |
| `measure.py` | uncapped CodeQL pass, direct and flow-derived rows, file count, dangling uses, target library patches |
| `scoring.py` | set algebra on `R` and `A`, test counts, completeness, attribution, `score_run` |
| `security.py` | `RiskScorer` over OSV, EPSS and KEV, `security_delta`, SBOMs |
| `trace.py` | `TraceRecorder` and `TraceCallbackHandler` (`trace.jsonl`, `messages/`) |
| `analysis.py` | `runs.csv`, `llm_calls.csv`, `summary.json`, figures |
| `gemini_cli.py`, `gemini_cli/Dockerfile` | the Gemini CLI arm |
