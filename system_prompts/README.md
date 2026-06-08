# System prompts

Loaded by `system_prompts/__init__.py`.

| File | Consumer |
|------|----------|
| `orchestrator.md` | Deep Agents main agent |
| `code_reviewer.md` | `code-reviewer-agent` (bounded search; avoid re-read loops) |
| `web_search_agent.md` | `web-search-agent` |
| `fixer_migrator.md` | Fixer subgraph ReAct migrator (read once, batch `compute_diff`) |
| `proposed_patch_formatter.md` | Legacy (fixer uses deterministic batch builder) |
| `patch_reviewer.md` | `patch-reviewer-agent` |
