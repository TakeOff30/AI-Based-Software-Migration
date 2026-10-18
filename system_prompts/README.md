# System prompts

Loaded by `system_prompts/__init__.py`.

| File | Consumer |
|------|----------|
| `orchestrator.md` | Deep Agents main agent (includes the CodeQL reviewer section, the budget and what each round returns); sent alone, without the Deep Agents sections (`utils.agent_middleware.OwnSystemPrompt`) |
| `web_search_agent.md` | `web-search-agent` |
| `fixer_migrator.md` | Fixer subgraph ReAct migrator (read once, batch independent calls, `grep_files`, the round's call budget); test-file rules per `test_edit_policy` and the rules against library stand-ins; `migration_spec.target_library` and the read-only installed-package tools |
| `proposed_patch_formatter.md` | Legacy (fixer uses deterministic batch builder) |
| `patch_reviewer.md` | `patch-reviewer-agent`; test-file scope per `test_edit_policy`, the rules against library stand-ins, a `rationale` for every approved test file, the last round's failing tests |
