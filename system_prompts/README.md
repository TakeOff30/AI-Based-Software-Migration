# System prompts

The prompts of the orchestrator and its subagents, one Markdown file each. `system_prompts/__init__.py` reads them at import time and exposes each one as a string.

- `orchestrator.md`: the Deep Agents orchestrator (`graph/deep_orchestrator.py`). It is sent on its own, without the default Deep Agents sections (`utils.agent_middleware.OwnSystemPrompt`).
- `web_search_agent.md`: the `web-search-agent` (`graph/subagents/web_search.py`).
- `fixer_migrator.md`: the migrator inside the fixer subgraph (`graph/subgraphs/fixer_graph.py`).
- `patch_reviewer.md`: the `patch-reviewer-agent` (`graph/subagents/patch_reviewer.py`).
- `proposed_patch_formatter.md`: loaded but not used by any agent, since the fixer builds its batch without a model.

The rules for test files in the fixer and reviewer prompts depend on `test_edit_policy`.
