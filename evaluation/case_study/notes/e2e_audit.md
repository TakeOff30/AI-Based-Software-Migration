# End-to-end audit of the case-study setup (2026-10-17)

Read-only audit of the harness and pipeline at `cs/T2` `b4f7b78`, triggered by the failed dspy run
`pipeline-dspy-anyllm-20261017T152724` (evidence in `supply_chain/runs/`). Six areas were reviewed in
parallel against the code and the run data: harness runner and scoring, orchestrator and budget, fixer
and tools, web search, test-edit gate / oracle / patch reviewer, Gemini CLI arm. The items marked
"checked" were re-verified by hand; the rest cite the code and run data the reviews quoted.

Paths are relative to the repository root on `cs/T2`.

## What actually broke the dspy run

1. **any-llm-sdk was never installed (checked).** `evaluation/case_study/runner.py:191-201`
   `source_checkout` returns a cached checkout if the folder exists and never re-applies changed setup
   patches. The cached dspy checkout was made at 09:07 with the earlier patch (litellm removed, nothing
   added). The run's `pyproject.toml` has neither litellm nor any-llm-sdk; `sbom_twin.json` has 31
   packages and no any-llm-sdk; 110 of 500 model messages contain `No module named 'any_llm'`. The
   pipeline was still told "any-llm-sdk 1.12.1 added", because that comes from the regenerated
   `sbom_target.json`. The `any_llm` the tests saw was the empty module the agent's `tests/conftest.py`
   creates when the import fails. The run is invalid as a measurement.
2. **Search was dead.** Yahoo now serves a result layout ddgs 9.16 cannot parse (0 hits from pages
   holding 10), DuckDuckGo blocks after one query, and both surface as "No results found", which the
   guard counts as host failure and stops research after two.
3. **The fixer faked the library in `tests/conftest.py`**, the gate and reviewer accepted it, and the
   fake also intercepted the oracle tests (every oracle traceback runs through
   `tests/conftest.py:_default_completion`).

## Blockers: a run cannot succeed, or its result is invalid

| ID | Area | Problem | Where | Fix |
|---|---|---|---|---|
| B1 | harness | Cached checkout ignores changed setup patches (checked) | `runner.py:191-201`, `_fresh_target` `:247-260` | Key the checkout on a hash of repo, commit and every setup patch, or rebuild each run; delete `workspace/case_study/dspy/{source,untouched}` now |
| B2 | harness | Study freeze hashes only the TOML, so patches, Dockerfile, SBOMs and cached `R_pre`/`measured` can change unnoticed | `run.py:164`, `study.py:98-101`, `runner.py:220-227` | Hash every file the subject references; recompute R when the hash differs |
| B3 | harness | No preflight: nothing checks the target imports and the source is gone before the first LLM call | after `_build_image` | In the image: `python -c "import any_llm"`, `pip show litellm` must fail; else `infra_fail` |
| B4 | oracle | Oracle lives in `tests/oracle/`, so the root `tests/conftest.py` (agent-editable) runs before it and can fake the library (checked via tracebacks) | `subjects/*/oracle_tests.patch`, `runner.py:397-415` | Ship the oracle outside the agent tree (`/opt/case_study/oracle`), run it in its own pytest process with its own ini, `--confcutdir`, `-o addopts=`; assert it collected exactly its node ids; add an autouse guard that fails if the target module has no `__file__` in site-packages or `litellm` is in `sys.modules` |
| B5 | gate | Gate only compares test functions, so conftest, helpers, `fake_provider.py`, oracle `conftest.py` can be rewritten freely; emptying `fake_provider.py` or adding `pytest.skip()` to the `provider` fixture passes | `graph/oracle/base.py:127-155`, `python_checker.py:179-185`, `test_edit_gate.py:54-56` | Refuse edits to protected paths (`protected_test_paths` in the TOML, `tests/oracle/**`); refuse added `sys.modules[...]`, `types.ModuleType`, `setattr`/monkeypatch on source or target library modules at module or autouse scope; refuse test-defined classes named like library members |
| B6 | gate | Pytest config and padding bypass: `[tool.pytest.ini_options]` edits are "production" with no gate; a `pytest_collection_modifyitems` hook in conftest passes; the count check is fooled by `def test_pad(): pass` | `test_edit_gate.py:49-51`, `scoring.py:232-237,320` | Refuse edits to pytest config and root conftest under any policy; compare node ids, not counts |
| B7 | scoring | The oracle is not scored: `tests_pass` is the whole suite; `migration_complete: true` with 0/19 oracle; `landed` ignores the oracle | `scoring.py:296-350`, `runner.py:397-415`, `CASE_STUDY_PLAN.md:238` | Separate `oracle_passed/oracle_total` from a junitxml run; success = oracle all pass and no regression in tests that never touched the source library; rename `migration_complete` to `outgoing_removed`; `landed` requires the oracle |
| B8 | knowledge | No agent can learn the target API: the fixer has only `list_files`/`read_file`/`compute_diff` inside the repo; the orchestrator tells it to "inspect the environment", which it cannot | `tools/staged_workspace.py:252-254`, `system_prompts/fixer_migrator.md:25-26`, `orchestrator.md` | Compute the target's runtime surface before the run (reuse `candidate_retrieval/services/runtime_surface.py`), put import roots and public members with signatures into the initial message and the fixer task; offer a read-only view of the target's site-packages (copied out of the image) |
| B9 | knowledge | Wrong import name: `import_name_for("any-llm-sdk")` gives `any_llm_sdk`, so the research digest drops every correct `any_llm` note and tells the model to use the wrong import | `utils/code_retrieval.py:26-47,99-105`, `orchestrator_delegate.py:296-303`, `research_digest.py:62-75` | Resolve import roots from `top_level.txt`/RECORD in the image; stopgap override `any-llm-sdk -> any_llm` |
| B10 | search | Yahoo parser misses the current layout; DuckDuckGo blocks after one query; blocks look like empty results | `tools/search_backend.py:185-204` | Yahoo engine subclass parsing both layouts (with saved-page tests); raise `EngineBlocked` on 202/403/429 |
| B11 | search | "No results" counts as host failure; two of them stop all research including `read_page`; the outage returns `status: ok, notes: 0`; the orchestrator prompt says not to retry | `graph/subagents/web_search.py:37,84,105-114`, `tools/knowledge.py:206-207`, `orchestrator_delegate.py:351-355`, `orchestrator.md:135-136` | Count only blocks and transport errors; never forbid `read_page`; return `research_unavailable`; record it in `run.json`; treat a run with no successful research as invalid |
| B12 | contamination | The target keeps dspy's full upstream history: 7288 commits, 1096 after the base date, including the real fix `d0b89320` (checked). The CLI can `git log --all`; the pipeline's fixer can read `.git` files | `runner.py:197-198,253`, `tools/repo_scope.py:30-51` | Give the target a one-commit history (`rm -rf .git && git init && commit`); refuse `.git/` in agent tools |
| B13 | CLI | Not a single agent: `invoke_agent` and `activate_skill` are declared to the model despite `enableAgents: False` (checked) | `gemini_cli.py:79-80` | `tools.exclude` them; assert the declared tool list after each run |

## High: biases the comparison or wastes most of a run

| ID | Area | Problem | Where | Fix |
|---|---|---|---|---|
| H1 | feedback | Rounds run pytest with `--maxfail=25`; the oracle sorts after `tests/clients`, so rounds 1-2 never showed it and round 3 showed 8 of 19; the saving is ~25 s per round | `run.py:197`, `runner.py:292-303` | `round_maxfail=0`, or run the oracle first and report it separately |
| H2 | feedback | Test feedback: at most 5 failures, 300 chars each, no traceback, location often `unittest/mock.py`; 1.1-1.6k of the 4k tail is deprecation warnings; summary lines cut at 80 columns | `graph/utils.py:17-19,322-355,595-637` | `-p no:warnings -rfE --tb=short`, `COLUMNS=250`; filter stdlib frames; short repo-only tracebacks |
| H3 | manifest | Test-companion bug: `packaging` leaves the runtime SBOM, pytest needs it, so pytest becomes a "companion" (checked): 404 `pytest.*` rows, 84k of the 97k-char fixer task, resent on all 452 calls (~5-9M tokens); also lists the oracle files as harness sites | `graph/test_companions.py:93-105`, `manifest_prompt.py:111-128` | For a substitution count only `source_libraries`; check the package is actually absent from the test image; exclude test runners and protected paths |
| H4 | reviewer | Reviewer fast path can auto-approve small edits to any `test_occurrences` file, which via H3 includes `tests/oracle/*` | `graph/subagents/patch_reviewer.py:110-116,139-158` | Exclude protected paths and conftest from the fast path |
| H5 | prompts | Prompts allow "mocks" and say "the oracle check at apply reverts such edits", so the reviewer approved `sys.modules` shims; the reviewer never sees test results; approvals carry no rationale | `system_prompts/patch_reviewer.md:33-37`, `fixer_migrator.md:100-109`, `manifest_prompt.py:32-35`, `patch_reviewer.py:61-71` | Explicit revise rules against library stand-ins; drop the "gate catches it" sentence; give the reviewer failing node ids; require a rationale for test-file approvals |
| H6 | gate | Exception-type check accepts a test-local fake class; added `monkeypatch.setattr` on code under test is invisible | `graph/oracle/base.py:31,74-80`, `python_checker.py:136-141` | Replacement types must resolve to a target-library import or a builtin; refuse new patches of the subject's own modules |
| H7 | budget | No per-round cap, no reserve, no no-progress stop; limits not shown to the orchestrator; the exhaustion fallback needs 20 rounds, unreachable at ~120 calls per round; round 5 started at 453/500 and produced nothing | `orchestrator_tools.py:35-56,149-173`, `utils/budget_tracker.py:96-118`, `graph/utils.py:554-576` | Show limit and remaining; refuse `run_fixer` below a reserve; per-round cap; stop on K rounds without oracle progress |
| H8 | fixer | Every round restarts from zero (re-reads: `test_lm.py` x36, `lm.py` x27); one tool call per turn; rounds 2-4 each hit the 80-read budget | `fixer_graph.py:370`, `staged_workspace.py:84-87,142-149` | Carry edited-file windows into the next round; ask for batched tool calls; range-aware duplicate-read check; add a grep tool |
| H9 | orchestrator | Between rounds it sees only counts: fixer summary and API mappings dropped, reviewer summary and per-file reasons dropped, accepted test edits shown only on rejection; rescan directives overwritten by test directives | `orchestrator_delegate.py:389-398,458-463`, `graph/utils.py:449-462` | Return the summaries and reasons; concatenate directives |
| H10 | orchestrator | Rescan reports 0 remaining while the code calls `any_llm` members that do not exist | `graph/utils.py:538-552` | Check target-library uses against the surface from B8 |
| H11 | infra labels | Missing dependency and dead search are labelled `llm_budget`; an oracle timeout does not change the reason; `llm_unavailable` missing from `TERMINATION_REASONS`; no search health check before a study | `runner.py:88-113,371-375,410-413`, `run.py:62-66` | Preflight search probe; `infra_fail` on preflight or oracle timeout; record search health per run |
| H12 | CLI | CLI samples at temperature 1, top_p 0.95 (checked); the pipeline at 0; study.json records 0 for both | `gemini_cli.py:75-84`, `utils/agent_utils.py:32` | Same sampling for both arms; record the real values |
| H13 | CLI | Shell commands with a pipe are refused by the CLI's policy despite `--yolo` (checked) | `gemini_cli.py:75-84` | Allow rule for `run_shell_command`; freeze the policy file |
| H14 | parity | CLI has Google search, `web_fetch`, and can import and read the installed target; the pipeline has neither in practice | `gemini_cli.py:75-84,207-213` | Decide and write down; to level, give the pipeline B8's surface and a read-only site-packages view, fix its search |
| H15 | CLI | On timeout the `docker run --rm` container keeps editing the tree and spending calls; no trace, no gate; labelled `llm_timeout` (rerun) | `gemini_cli.py:152,214-217` | `--name` + `docker kill`; gate and trace in `finally`; own termination reason |
| H16 | CLI | Test-edit rule applied only after the run, without feedback during it | `gemini_cli.py:70,178` | In-run check via a wrapper test command; keep the post-run pass |
| H17 | concurrency | Workspace path, image tag and CodeQL folder have no study id; the first arm to finish `docker rmi`s the other's image | `runner.py:237-266,394` | Put the study id in all three |

## Medium

- **Reproducibility.** `pipeline_dirty: true` not held fixed and the diff not saved; `snapshot_mode` not frozen (`live`, nothing recorded); `model_knowledge_cutoff` null; `max_turns` and CLI timeout not in `StudyConfig`; `environment_profile` stores the constant even when overridden (`study.py:62-83`, `run.py:213,269`).
- **Records.** Test-edit verdicts reach neither `run.json` nor `outcome.json` for either arm (`runner.py:376-385,440-481`, `gemini_cli.py:178-183`); `agent.diff` omits new files (`runner.py:448`); the abort outcome keeps the first 8000 chars of the test output, not the last (`deep_orchestrator.py:310,332,358`); model reasoning is not stored.
- **Metrics.** `call_site_recall` counts flow-derived sites (`.data`, `.choices`) that need no change (`scoring.py:313-336`); `manifest_size` counts lines not sites; try/except import wrappers count as off-target edits; analysis mixes arms (no `harness` column) and counts infra runs in pass@1; CLI `manifest_recall=0.0` and attribution `manifest` are meaningless for the CLI (`scoring.py:259-271`).
- **CLI accounting.** `llm_calls` and tokens undercount (exporter drops its last batch: 8 recorded vs 10 real in the smoke); helper calls (loop detection, compression, search) not labelled; CLI test runs not counted or time-capped (`gemini_cli.py:100-112,314-330`).
- **Orchestrator prompt** still describes deepagents tools it does not have (`deep_orchestrator.py:376-385`); initial message shows `max_retries: 5` and 33 changed packages, and labels a conftest ImportError as `test_failure`.
- **Search.** Snapshot misses in replay count as host failures and `None` pages are recorded (`search_backend.py:229-249`); unversioned PyPI docs describe 1.37.0 not 1.12.1 (`knowledge.py:118`); `page_text` flattens raw README and JSON; PyPI README (`info.description`) never used although it holds the import examples.
- **Subjects.** praisonai still ships `AGENTS.md` (871 lines) and `.cursorrules`; both Dockerfiles cite `subjects/<id>/README.md` for deselect reasons that do not exist; a timed-out test leaves its container running (`tools/execution.py:90-101`).

## Low

nanobot-era leftovers (`smoke.sh` default subject, README §"The subject: nanobot", certbot/tweepy comments);
`write_file`/`copy_file` decide "test file" by bare name (`tools/write_tools.py:54,121`);
`compute_diff` cannot create files; duplicate `except BudgetExceeded`; duplicate-query budget order;
90 s lookup deadline shorter than a worst-case search; API key visible to the CLI's shell (unverified);
binary test files crash the CLI's post-run gate; CLI build id not recorded; `sandbox_enabled: true` in
telemetry although none ran.

## Decisions that are the user's, not code fixes

1. Success criterion: oracle all pass (+ no regressions outside litellm-touching tests), or the full suite.
2. Whether the Gemini CLI keeps Google search, `web_fetch` and shell access to installed packages, or
   both arms get the same knowledge sources.
3. Whether the pipeline gets a read-only view of the installed target library.
4. Whether test files that mock litellm internals may be rewritten (they cannot pass otherwise under
   `harness_only`), or are excluded from the criterion.

## Not verified

- Whether a correct any-llm migration can make dspy's litellm-mocking tests pass under `harness_only`.
- Exact Gemini CLI 0.63.0 settings keys for tool exclusion, policy rules, sampling and loop detection.
- Orphan-container behaviour (from Docker semantics, not reproduced).
