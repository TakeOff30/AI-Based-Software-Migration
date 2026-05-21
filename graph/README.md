# Graph

LangGraph pipeline and (upcoming) Deep Agents orchestrator node.

## Modules

- **`pipeline_graph.py`** — Legacy linear migration workflow (baseline → retrieve → migrate → execute → validate).
- **`orchestrator_graph.py`** — New workflow: `baseline_tests` → `deep_orchestrator` → END.
- **`deep_orchestrator.py`** — `create_deep_agent` orchestrator + subagents + apply/test tools.
- **`utils.py`** / **`blackboard_sync.py`** — Apply proposed patches, run tests, merge `task` results.
- **`blackboard_utils.py`** — Merge subagent structured outputs onto `Blackboard`.
- **`subagents/`** — `code_reviewer`, `web_search`, `patch_reviewer` SubAgent specs; `fixer` CompiledSubAgent.
- **`subgraphs/fixer_graph.py`** — propose patches → `ProposedPatchBatch` (no apply/test; orchestrator handles those).
- **`subagent_results.py`** — Parse `response_format` JSON from `task` tool messages.

Use `graph.orchestrator_workflow` with initial state `{"blackboard": Blackboard(spec=…).model_dump()}`.
