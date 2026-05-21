# Graph

LangGraph pipeline and (upcoming) Deep Agents orchestrator node.

## Modules

- **`pipeline_graph.py`** — Current linear migration workflow (baseline → retrieve → migrate → execute → validate).
- **`blackboard_ops.py`** — Merge subagent structured outputs onto `Blackboard`.
- **`subagents/`** — `code_reviewer`, `web_search`, `patch_reviewer` SubAgent specs; `fixer` CompiledSubAgent.
- **`subgraphs/fixer_graph.py`** — propose patches → `ProposedPatchBatch` (no apply/test; orchestrator handles those).
- **`subagent_results.py`** — Parse `response_format` JSON from `task` tool messages.

The orchestrator will call `create_deep_agent(model=make_chat_ollama(...), subagents=[build_code_reviewer_subagent(), …])` from `deep_orchestrator.py`.
