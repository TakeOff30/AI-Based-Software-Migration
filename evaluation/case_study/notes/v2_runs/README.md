# Case study v2: measured runs

The measured runs of the case study: gemini-3.8-flash on the Gemini provider, one run per cell. Run
results are git-ignored and kept locally. The originals are in `evaluation/results/case_study/<study>/`
of the worktree `.claude/worktrees/v2-runs`; this folder holds untracked copies of the result files
(`study.json`, `run.json`, `outcome.json`, `agent.diff`, `labels.jsonl`, `prices.toml`, `runs.csv`,
`summary.json`, figures). Only this README is tracked.

| Studies | Freeze | Subject |
| ------- | ------ | ------- |
| `v2-pipeline`, `v2-geminicli` | `case-study-v2-freeze` (`bb61cc1`) | dolphinscheduler |
| `v2.1-pipeline`, `v2.1-geminicli` | `case-study-v2.1-freeze` (`1f50ebc`) | dspy |

v2.1 changed only dspy's suite command (`--continue-on-collection-errors`) and the `landed` rule (the
target library must be left unpatched), so the dolphinscheduler runs of v2 stand. The v2 dspy runs are
superseded and not kept (`v2-geminicli/dspy/rep1` holds only an empty `gemini_cli/checks` folder).

| | dspy | dolphinscheduler |
| - | ---- | ---------------- |
| Pipeline | failed, `llm_budget`, oracle 18/21 | success, landed |
| Gemini CLI | success, not landed (24 patches onto `any_llm`) | success, landed |
