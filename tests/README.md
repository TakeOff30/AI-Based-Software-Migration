# Tests

Unit tests of the pipeline and of `candidate_retrieval`.

- `unit/`: the pipeline: tools, subagents, the orchestrator, the CodeQL code reviewer, the oracle, budget and logging helpers. `unit/conftest.py` holds the shared `MigrationSpec` factory; `unit/data/` and `unit/fixtures/` hold the test inputs.
- `candidate_retrieval/`: the dependency search, the CodeQL queries, the ranking and the snapshot store.

The evaluation has its own tests in `evaluation/tests/` and `evaluation/case_study/tests/`. `pyproject.toml` lists all three folders as test paths. The repository's root `conftest.py` unsets every key named in `.env` before each test, so the results do not depend on the developer's `.env`.

```bash
uv sync
uv run pytest -q
```
