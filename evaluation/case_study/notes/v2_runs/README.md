# Case study v2: measured runs (gemini-3.8-flash, one run per cell)

The result files of each final run (`run.json`, `outcome.json`, `agent.diff`) and of each study
(`study.json`, `summary.json`, `runs.csv`, `prices.toml`, figures). Logs (traces, test rounds, message and
CLI session logs) are git-ignored; the full run folders stay in the worktree `.claude/worktrees/v2-runs`. `labels.jsonl` per study: failure labels (`CASE_STUDY_PLAN.md`
§5C.1) and passing-run checks.

| Study | Freeze | Runs |
|---|---|---|
| `v2-pipeline`, `v2-geminicli` | `case-study-v2-freeze` (`bb61cc1`) | dolphinscheduler |
| `v2.1-pipeline`, `v2.1-geminicli` | `case-study-v2.1-freeze` (`1f50ebc`) | dspy (final) |

v2.1 changed only dspy's suite command (`--continue-on-collection-errors`) and the `landed` rule (the
target library must be left unpatched), so the dolphinscheduler runs stand. The v2 dspy runs, superseded
by v2.1, are not kept here (CHANGELOG records what they showed).

| | dspy | dolphinscheduler |
|---|---|---|
| Pipeline | failed, `llm_budget`, oracle 18/21 | success, landed |
| Gemini CLI | success, not landed (24 patches onto `any_llm`) | success, landed |
