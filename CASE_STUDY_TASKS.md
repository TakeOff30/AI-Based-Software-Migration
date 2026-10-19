# Case study v2: litellm proxy CVE, two repositories, multi-agent pipeline vs Gemini CLI

## Status

Each session updates its own row: `in progress` when it starts, `done` with its outputs when it ends.

| Task | Status | Branch | Outputs |
|---|---|---|---|
| T0 tasks file | done | case-study | `CASE_STUDY_TASKS.md` |
| T1 repo search | done | cs/T1 | `evaluation/case_study/notes/repo_search.md` (pair: chemprop + anomalib, Lightning CVE-2026-58659, deps at base-commit date) |
| T1b supply-chain repo search | done: dspy + PraisonAI subjects, smoke-tested | cs/T1b | `evaluation/case_study/notes/repo_search_supply_chain.md`, `notes/supply_chain/`, `subjects/dspy*`, `subjects/praisonai*` |
| T2 Gemini CLI arm + smoke tests | done (S1, S2 pass on gemini-3.8-flash) | cs/T2 | `evaluation/case_study/gemini_cli.py`, `gemini_cli/Dockerfile`, `smoke.sh`, `smoke_check.py` |
| T3 candidate retrieval | in progress | cs/T3 | |
| T1b repo search v2 | in progress | cs/T1b | |
| T1c TPL search v3 (Java) | done: dolphinscheduler subject on the merged harness (fastjson → Gson, retrieval's pick; 113 sites, Maven oracle 44 tests); full-budget pipeline pilot `t1c-ds-pilot3` ran end to end with the Jackson target (success, 431 calls) | cs/T1c | `evaluation/case_study/notes/repo_search_tpl_v3.md`, `notes/tpl_v3/`, `subjects/dolphinscheduler*`, README "Maven subjects" |
| T4a smaller subject | todo (after T3) | cs/T4a | |
| T4b bigger subject | todo (after T3) | cs/T4b | |
| T5 docs v2, drop nanobot | todo | cs/T5 | |
| T6 pilots + freeze | todo (after T2, T4) | cs/T6 | |
| T7 measured runs | done: 4 cells on gemini-3.8-flash; dspy cells rerun after the v2.1 fixes | case-study | `evaluation/case_study/notes/v2_runs/` |
| T8 analysis + walkthroughs | in progress: analysis and labels done; walkthroughs pending | cs/T8 | `notes/v2_runs/*/labels.jsonl`, `summary.json`, `figures/` |

## Context

The case study (`CASE_STUDY_PLAN.md`, harness in `evaluation/case_study/`) currently has one
subject, nanobot. nanobot ships an affected litellm (1.82.6) but never runs litellm's proxy server,
where all 33 advisories on that release live. The supervisors asked for:

- one priority vulnerability that the migration must fix;
- a qualitative walkthrough plus quantitative evaluation;
- the multi-agent pipeline compared with a single-agent harness on a **smaller** and a **bigger**
  codebase, reporting tokens spent and where each one fails. Hypothesis to test: the multi-agent
  pipeline spends more but completes the migration more often.

Decisions taken with the user (2026-10-11):

| Decision | Value |
|---|---|
| Design | Embedded single case: "moving off litellm's vulnerable proxy server", two units of analysis (smaller repo, bigger repo) |
| Priority vulnerability | **CVE-2026-42208** (GHSA-r75f-5x8p-qvmc): SQL injection in the litellm proxy's API-key verification; CISA KEV since 2026-05-08; fixed in litellm 1.83.7 |
| Repositories | Both must run litellm's proxy server from Python code on an affected release (< 1.83.7, never 1.82.7/1.82.8). Smaller: call sites similar to nanobot (`\|R\|` = 26). Bigger: considerably more call sites (≥ 4x) |
| nanobot | **Dropped** as a subject; its four pilots stay in `CHANGELOG.md` as the tuning record |
| Migration target | Candidate retrieval (DeepSeek, one run per repo) proposes candidates; **the user picks the target library by hand** |
| Single-agent arm | **Gemini CLI**, pinned version, run unattended |
| Model, both arms | **gemini-3.8-flash** (lab key) |
| Runs | **1 per cell** (2026-10-18; the evaluation is qualitative): {pipeline, Gemini CLI} x {smaller, bigger} = 4 measured runs |
| Budget | Pipeline keeps 500 LLM calls / 20 fixer rounds; Gemini CLI gets the matching 500-turn cap |
| Subjects, changed by T1 (2026-10-13) | **chemprop + anomalib migrating off Lightning**; priority CVE-2026-58659 (`lightning` < 2.6.6), trigger the `pytorch-lightning` 2.6.2/2.6.3 compromise; each subject resolves dependencies at its base-commit date. Replaces the litellm rows above; see `evaluation/case_study/notes/repo_search.md` |

## Shared context for every session (read first)

- Repo: `/Users/oliver/workspace/AI-Based-Software-Migration`, base branch `case-study` (pushed,
  head `872d8ed` at planning time). Each task works on its own branch `cs/<task-id>` in its own
  worktree, commits there, pushes, and leaves merging to the user. Never commit `data/`.
- Rules: `AGENTS.md` (test-first for non-trivial logic, update the module README, log every feature
  in `CHANGELOG.md`). Candidate-retrieval code changes belong on branch `recon-pipeline`
  (worktree `.claude/worktrees/recon-pipeline`); tasks here only *run* it.
- Runtime: the harness runs in the `case-study` compose service (`evaluation/case_study/Dockerfile`:
  CodeQL 2.27.0, Trivy 0.75.0, digest-checked). Start the frozen PyPI proxy first:
  `docker compose up -d pypi-timemachine`, then
  `docker compose run --rm --no-deps case-study --study <id> --subject <toml> ...`.
  Each subject resolves its dependencies at its own base-commit date (T1 decision, 2026-10-13):
  its Dockerfile sets `PIP_INDEX_URL=http://localhost:5000/snapshot/<date>`.
- Secrets the user adds to `.env` (never written by a session): `GEMINI_API_KEY`,
  `OPENROUTER_API_KEY` (DeepSeek for retrieval), `LIBRARIES_IO_API_KEY` (present).
  Pipeline on Gemini: `LLM_PROVIDER=gemini`, `MODEL=gemini-3.8-flash`, run with
  `--reasoning default` (Gemini sent malformed tool calls with reasoning on; see CHANGELOG).
- Reusable pieces:
  - `evaluation/case_study/subjects/nanobot.toml` + `subjects/nanobot/` — template for a subject
    (Dockerfile, `setup.patch`, SBOMs, `sbom_command`, `test_edit_policy`, `reference_tests`).
  - `RunnerSettings.pipeline` (`evaluation/case_study/runner.py`) — injection point for another
    harness: a callable `(spec, *, callbacks, on_update) -> PipelineOutcome`.
  - `graph/deep_orchestrator.py::_substitution_task(spec)` — the facts the orchestrator is told.
  - `graph/test_edit_gate.py::TestEditGate` + `graph/oracle` — the harness-only test-edit rule.
  - `evaluation/case_study/trace.py::TraceRecorder.record()` — trace records (`kind: llm_call`, …).
  - `evaluation/case_study/security.py::write_pip_sbom`, `CaseStudyRunner.untouched_checkout`.
- Status lives in `CASE_STUDY_TASKS.md` (created by T0). Each session sets its task's row to
  `in progress` when it starts and `done` with its output paths when it ends.

## Task graph

```
T0 tasks file ─┬─> T1 repo search ──> [user approves pair] ──> T3 retrieval ──> [user picks targets] ──> T4a/T4b subjects
               ├─> T2 Gemini CLI arm + smoke tests (needs GEMINI_API_KEY for the smoke run)
               └─> T5 docs rewrite (skeleton now, numbers after T4)
T2 + T4a + T4b ──> T6 pilots + freeze ──> T7 measured runs (4) ──> T8 analysis + walkthroughs
```

T1, T2 and T5 can run in parallel in separate sessions. T4a and T4b can run in parallel.

## Tasks

### T0 — Put this plan in the repo (5 min)
- Copy this plan to `CASE_STUDY_TASKS.md` at the repo root with a status table (task, status,
  branch, outputs). Commit on `case-study` directly, push.
- Done when: the file is on `origin/case-study`.

### T1 — Find a smaller and a bigger repository that run the vulnerable proxy
- Depends on: T0. Parallel with: T2, T5. Research only, no pipeline code.
- Criteria for each repo:
  1. Python; depends directly on `litellm` (or `litellm[proxy]`) pinned or resolving to a release
     affected by CVE-2026-42208 (< 1.83.7; not 1.82.7/1.82.8). Check the pin in its lock or
     manifest at the chosen base commit.
  2. **Runs the proxy server from Python code**: imports under `litellm.proxy` (e.g.
     `litellm.proxy.proxy_server`, `user_api_key_auth`, `ProxyConfig`), embeds or extends the
     proxy app. A repo that only deploys the proxy Docker image from YAML has no Python code to
     migrate — reject it.
  3. Offline-runnable tests (no external DB/network for the tests that gate success), permissive
     licence, not archived, not in TimeMachine-bench (exclusion list from
     `benchmark/timemachine-bench/benchmark/data/v1/*.jsonl`).
  4. Builds against the 2026-10-01 PyPI snapshot.
  5. Size, measured in **call sites into litellm** (`|R|`, the same CodeQL count the harness uses):
     - smaller: similar to nanobot, whose `|R|` = 26 in 3 files — aim for about 15–40 sites;
     - bigger: considerably more call sites — at least 4x the smaller (≈ 100+ sites), ideally
       spread over more files. File count is reported but call sites decide.
     Screen with grep counts; confirm the two finalists with CodeQL (`run --measure-only` on a
     draft subject file) before asking the user to approve.
- Method: `gh search code` for `from litellm.proxy` / `litellm.proxy.proxy_server` in Python
  files and `litellm[proxy]` in manifests; shallow-clone candidates into the session scratchpad;
  count `litellm` and `litellm.proxy` uses with grep; read the tests. Cite only URLs opened.
- Output: `evaluation/case_study/notes/repo_search.md` — candidates table (URL, stars, licence,
  last commit, litellm version, proxy usage with file:line evidence, call-site counts (grep and,
  for the finalists, CodeQL `|R|`), files, test framework/offline), recommended smaller + bigger
  pair with reasons, base commit SHAs.
- Done when: the user approves the pair (record the approval line in the notes file).

### T2 — Gemini CLI harness arm and the two smoke tests
- Depends on: T0. Parallel with: T1, T5. Smoke runs need `GEMINI_API_KEY`; develop and test on
  nanobot (its subject files stay until T5 removes them).
- Build (test-first, `evaluation/case_study/`):
  1. `gemini_cli/Dockerfile`: `ARG BASE` (the subject's test image) + Node + pinned
     `@google/gemini-cli@<version>` + non-root user. Telemetry and auto-update off. Record the
     version in `study.json`.
  2. `gemini_cli.py`: a callable for `RunnerSettings.pipeline`. It
     - renders the task from `MigrationSpec`: the `_substitution_task(spec)` facts, scope, the
       in-container test command, the harness-only test rule, "unattended: never ask, stop when
       done". Nothing the pipeline's agents compute (no manifest, no research);
     - runs `gemini -p <task> --yolo --output-format stream-json -m gemini-3.8-flash` in the
       container on the target checkout, with `GEMINI_CLI_TRUST_WORKSPACE`, a 500-turn session cap,
       the context-file name pointed at a name that does not exist (so `GEMINI.md`/`AGENTS.md` in
       the repo are not loaded), subagents off if the pinned version has them;
     - writes one `llm_call` trace record per model turn from the stream events (tokens in / out /
       cached, latency) and `tool_call` records, via the `TraceRecorder` held by the
       `TraceCallbackHandler` in `callbacks`; falls back to one aggregate record if the version only
       reports totals;
     - after exit, checks every changed test file with `TestEditGate`/`graph/oracle` against the
       source tree and restores files whose edits break the oracle rule; records them as
       `test_edits`;
     - returns `PipelineOutcome` (status from exit + turn cap; turn cap maps to `llm_budget`).
  3. `run.py`: `--harness pipeline|gemini-cli`, frozen in `study.json` so arms cannot mix in one
     study.
  4. Unit tests: stream-json → trace records; test-edit restore on a diff; task text contains the
     spec facts and no manifest. Module README + CHANGELOG.
- Smoke tests (script `evaluation/case_study/smoke.sh`, results under
  `evaluation/results/case_study/smoke-*`), each a few cents:
  - **S1 pipeline**: nanobot, `LLM_PROVIDER=gemini`, `MAX_LLM_CALLS=30`, `--reasoning default`,
    1 rep. Pass: tool calls parse (no `MALFORMED_FUNCTION_CALL` loop), `trace.jsonl` has
    `llm_call` records with tokens, `run.json` ends with a pipeline outcome (not `harness_error`).
  - **S2 Gemini CLI**: nanobot, turn cap 10, a canary `GEMINI.md` at the repo root saying
    "write CANARY into README". Pass: it reads, edits and runs the tests; trace has tokens; the
    canary is ignored; the process ends on its own; the oracle and scoring run.
- Done when: unit tests pass, S1 and S2 pass (or their failure is diagnosed and recorded in the
  notes), branch pushed.

### T3 — Candidate retrieval per repository (one DeepSeek run each) → user picks the target
- Depends on: T1 approved (chemprop + anomalib, see `evaluation/case_study/notes/repo_search.md`).
- Code: run `candidate_retrieval.main` from the `recon-pipeline` worktree at its current head
  (record the SHA), with the CodeQL binary on PATH:
  `python -m candidate_retrieval.main pypi <checkout at base commit> lightning 2.6.1 --mode record
  --snapshot-id <id> --data-dir <main checkout>/data/priors`. API mapping always runs (LLM
  discovery was removed in 54a952f) and needs the model settings:
  `LLM_PROVIDER=openai OPENAI_API_BASE=https://openrouter.ai/api/v1
  MODEL=deepseek/deepseek-v4-flash:floor` (key from `.env`; `.env`'s `LLM_PROVIDER=openrouter` is not
  a value this code accepts). `GITHUB_AUTH_TOKEN=$(gh auth token)` for Scorecard.
- Inputs: chemprop at `673a87ca` and anomalib at `f19431f`, both on `lightning` 2.6.1.
- Output per repo: `evaluation/case_study/notes/candidates_<repo>.md` — ranked candidates
  (kind, relation, coverage, security features, score) **and** every gate-dropped candidate with
  its drop reason (the gate still drops cross-API substitutes; the user may pick one anyway).
- For the user's pick, record (Part B, one LLM, one pick):
  - is CVE-2026-58659 fixed (`lightning` ≥ 2.6.6) or absent (other library)?
  - advisories the pick introduces (OSV on the pick and its dependencies at the subject's
    base-commit date);
  - reachability of those advisories from the repo's code;
  - expected breaking changes and API coverage.
- Done when: the user's choice of target library per repo is written in the notes file.

### T4a / T4b — Subject files for the smaller / bigger repo
- Depends on: T3 choice for that repo. T4a and T4b run in parallel.
- Using nanobot's files as the template: `subjects/<id>.toml` (migration_type and libraries from
  the pick, `outgoing` prefixes, `scope`, `test_edit_policy`, `sbom_command`, `reference_tests`),
  `subjects/<id>/Dockerfile`, `setup.patch` (the developer's dependency change, and removal of
  agent instruction files: `GEMINI.md`, `AGENTS.md`, `CLAUDE.md`, `.cursor/`, `.claude/`, `.agents/`
  — Gemini CLI auto-loads every `GEMINI.md` and the harness refuses to start it while one exists),
  SBOM pair.
- Verify: tests green on the untouched environment (record `reference_tests`, deselect only
  environment-drift failures with a one-line reason); baseline fails in the target environment;
  `--measure-only` gives `files_total`, `|R|`; CodeQL rows include the repo's `load_from_checkpoint`
  call (reachability evidence for CVE-2026-58659); the SBOM command lists `lightning` 2.6.1.
- Done when: `--measure-only` and one baseline run succeed in the container; branch pushed.

### T5 — Rewrite the plan and harness README for v2; drop nanobot
- Skeleton can start after T0 (parallel with T1/T2); numbers filled after T4.
- `CASE_STUDY_PLAN.md`: embedded single case; CVE-2026-42208 as priority and why not the
  compromise advisory (GHSA-5mg7 covers 1.82.7/1.82.8 only); research questions incl. the
  single-vs-multi hypothesis stated before the runs; the 4-run matrix and why one run per cell (qualitative; each result is one sample); Part B (one pick);
  Gemini CLI as the single-agent harness and why (native model, no proxy; Claude Code would need an
  unsupported translation proxy); related work (SWE-Chain, SWE Refactor Bench, DEPBENCH, FreshBrew)
  and the narrowed novelty claim (dependency *substitution*); threats (one model; Gemini CLI tuned
  for Gemini; single annotator; CVE reachability).
- Harness README: two subjects, the `--harness` flag, Gemini CLI image. Remove nanobot's subject
  files (git history keeps them); CHANGELOG entry.
- Done when: no doc mentions nanobot as a subject; plan matches this task list.

### T6 — Pilots and freeze
- Depends on: T2, T4a, T4b.
- One pilot per cell (4 runs, `--allow-dirty` not allowed: commit first). Fix infrastructure only;
  every change gets a CHANGELOG line with the evidence. Then: write `prices.toml`
  (gemini-3.8-flash rates, dated), tag the commit (`case-study-v2-freeze`), record the model cutoff.
- Done when: all four pilots end with a pipeline/harness outcome (not `harness_error` /
  `infra_fail`) and the tag is pushed.

### T7 — Measured runs
- Depends on: T6. Two study ids, one per arm (e.g. `v2-pipeline`, `v2-geminicli`), each with both
  subjects, `--reps 1`, `--snapshot-mode replay --snapshot-id <the pilot's snapshot id>` so the
  web and changelog lookups the pilots recorded are replayed. Infrastructure
  failures rerun with `--rerun REASON`; pipeline failures are data.
- Done when: 4 run folders with `outcome.json`; `journal.jsonl` explains every rerun.

### T8 — Analysis, labels, walkthroughs
- Depends on: T7.
- `python -m evaluation.case_study.analysis --study ...` per study; label failed runs with the
  codebook (`CASE_STUDY_PLAN.md` §5C.1) into `labels.jsonl`; passing-run review (does streaming /
  the proxy auth path actually work? residual refs?); compare tokens and failure location per arm
  per repo; security delta (CVE-2026-42208 eliminated, introduced advisories, reachability).
- Qualitative walkthrough for **both** repositories: one run each, narrated from the trace.
- Done when: figures, `summary.json`, `labels.jsonl` and the two walkthroughs exist.

## Verification (end to end)

- Unit: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python -m pytest -q tests/unit evaluation/case_study/tests`
  stays green after every task (602 at planning time).
- T2: S1 and S2 smoke checks above, from their run folders.
- T4: `--measure-only` and a baseline run per subject in the container.
- T6: four pilots end with real outcomes; `study.json` records `harness`, model, Gemini CLI
  version, prompt hashes.
- T8: every number in the write-up regenerates from the run folders with `analysis.py`.

## Cost (rough)

Retrieval and smoke tests: cents. Pilots + 4 measured runs on gemini-3.8-flash: check the current
price in T6 before running; the 500-call / 500-turn caps bound every run.
