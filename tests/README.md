# Unit tests

Focused pytest suite grouped by domain:

| Module | Coverage |
|--------|----------|
| `test_tools.py` | diff, write, filesystem, execution tools |
| `test_subagents.py` | fixer, code reviewer, patch reviewer, fixer graph |
| `test_pipeline.py` | blackboard, orchestrator, patch apply, migrator batch |
| `test_evaluation.py` | SBOM adapter, outcome mapping, results JSONL |
| `test_utils.py` | budget limits, structured output, JSON extraction |

Shared fixtures live in `conftest.py`.

## Run

```bash
uv sync --group dev
uv run pytest tests/ -q
```

Verbose:

```bash
uv run pytest tests/ -v
```
