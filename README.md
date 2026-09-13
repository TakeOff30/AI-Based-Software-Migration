# Agentic Library Migration Pipeline

An agentic pipeline to automatically migrate Python codebases given SBOM of the source repo and the expected SBOM of the target repo in CycloneDX format. It identifies breaking API changes from SBOM diffs, locates affected call sites, generates and applies patches, then validates success by running tests iterating until the test suite passes or retries are exhausted.

Evaluation is performed against the [TimeMachine-bench](https://arxiv.org/abs/2501.07354) benchmark (EACL 2026), which is made of Python repositories with documented migration tasks.

---

## Layout

- **`graph/`** — LangGraph workflow (retrieve → plan → execute → validate loop).
- **`models/`** — Pydantic types for state and artifacts (`MigrationSpec`, manifests, plans, reports).
- **`tools/`** — Filesystem, diff, execution (`run_tests`), knowledge helpers.
- **`system_prompts/`** — Prompt text loaded at runtime.
- **`utils/`** — Config loading, logging, venv setup for the target repo.
- **`evaluation/`** — TimeMachine runner, metrics, task data.
- **`candidate_retrieval/`** — Standalone pipeline to find substitute dependencies on PyPI and Maven: CodeQL usage → keywords → OSV version candidates + Deep Agents web discovery → deterministic analogical gate → security ranking. Agents discover and cite; they never rank. Runs `live`, `record` or `replay` against a frozen corpus. See `candidate_retrieval/README.md`. Its `CodeQLAnalyzer` is also used by `graph/code_retriever_node.py`, and `tools/search_backend.py` gives the migration pipeline's `web_search` the same three modes.
- **`main.py`** — Builds `MigrationSpec` from `pipeline.toml`, runs the graph, prints the final `ValidationReport`.

---

## Pipeline (LangGraph)

```
START → baseline_tests → retrieve_code → migrate_code
    → format_plan → execute_migration → validate_migration
    → (retry migrate…validate or END)
```

- **baseline_tests** — Runs the configured test command once on the target repo before migration (baseline output for later nodes).
- **retrieve_code** — Deterministic CodeQL scan of the target repo for call sites of every package in the SBOM diff, mapped straight to a typed `OccurrenceManifest`. No LLM in this step, so retrieval is reproducible and cannot invent occurrences. Requires the `codeql` CLI (present in the Docker image).
- **migrate_code / format_plan** — Produce patches / `MigrationPlan` (formatter enforces structured output).
- **execute_migration** — Apply patches with guardrails (no writes to source or test trees unless allowed by tools).
- **validate_migration** — Re-run tests, parse failures, set `next_action`: `success`, `retry`, or `abort`.

State is a single `PipelineState` carrying `migration_spec`, the `OccurrenceManifest`, plans, execution and validation reports, and retry counters.

---

## Config

**`pipeline.toml`** (paths relative to the repo root unless noted):

```toml
[project]
source_repo = "my_project"       # folder under repo root with pristine source
target_repo = "migration_output" # working copy the pipeline edits

[sbom]
source = "resources/sbom-source.json"
target = "resources/sbom-target.json"

[migration]
type = "version"                 # or "substitution"
python_version = "3.12"
max_retries = 5
test_command = "{python} -m pytest -q"   # {python} = venv in target repo

[venv]
binary_substitutions = {}       # e.g. psycopg2 -> psycopg2-binary
extra_packages = []
```

**Environment** — Graph nodes use **LangChain `ChatOllama`**: set `MODEL` (Ollama model name) and `OLLAMA_BASE_URL` (default `http://localhost:11434`). Optional: `AGENTOPS_API_KEY` for AgentOps.

Runs append a timestamped log under **`logs/`** (node updates and agent/tool traces).

---

## Run locally

```bash
uv run python main.py
```

For benchmarks, start the frozen PyPI proxy if task Dockerfiles need it, then use the evaluation module (see below).

---

## Evaluation

Dataset: `evaluation/data/timemachine-bench-verified.jsonl` (repo URL, commit, patches, gold diff, Docker snapshot, test runner, difficulty).

Loop per task: clone, apply benchmark patch, build image with pinned deps, run this pipeline, run tests in Docker, record diff. Metrics: **pass@1** (tests pass), **prec@1** (overlap with gold patch), stratified by difficulty/modules.

```bash
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner --limit 3   # smoke
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner               # full
```

Artifacts: `evaluation/results/run_<timestamp>_<model>.jsonl` and `.metrics.json`.

**Docker stack:** `pypi-timemachine` (frozen index), `agentic-pipeline` (runner + Docker-out-of-Docker for per-task images), optional **`ollama`** / **`ollama-pull`** in `docker-compose.yml` for GPU-backed local models.
