# Case study v2: measured runs (gemini-3.8-flash, one run per cell)

Run results are git-ignored. They live in `evaluation/results/case_study/<study>/` of the worktree
`.claude/worktrees/v2-runs`, with copies of the result files (`run.json`, `outcome.json`, `agent.diff`,
`labels.jsonl`, `summary.json`, figures) here, also untracked.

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
