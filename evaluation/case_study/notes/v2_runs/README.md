# Case study v2: measured runs (gemini-3.8-flash, one run per cell)

Copies of the run folders from `evaluation/results/case_study/` (git-ignored), without the per-call
message logs (`messages/`) and the Gemini CLI session logs and telemetry; the full folders stay in the
worktree `.claude/worktrees/v2-runs`. `labels.jsonl` per study: failure labels (`CASE_STUDY_PLAN.md`
§5C.1) and passing-run checks.

| Study | Freeze | Runs |
|---|---|---|
| `v2-pipeline`, `v2-geminicli` | `case-study-v2-freeze` (`bb61cc1`) | dolphinscheduler (final), dspy (superseded) |
| `v2.1-pipeline`, `v2.1-geminicli` | `case-study-v2.1-freeze` (`1f50ebc`) | dspy (final) |

v2.1 changed only dspy's suite command (`--continue-on-collection-errors`) and the `landed` rule (the
target library must be left unpatched), so the dolphinscheduler runs stand. `v2-*/runs.csv` and
`summary.json` were computed with the v2 rule: they show the superseded Gemini CLI dspy run as landed.

| | dspy | dolphinscheduler |
|---|---|---|
| Pipeline | failed, `llm_budget`, oracle 18/21 | success, landed |
| Gemini CLI | success, not landed (24 patches onto `any_llm`) | success, landed |
