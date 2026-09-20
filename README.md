# Agentic Library Migration Pipeline

An agentic pipeline to automatically migrate Python codebases given SBOM of the source repo and the expected SBOM of the target repo in CycloneDX format. It identifies breaking API changes from SBOM diffs, locates affected call sites, generates and applies patches, then validates success by running tests.

Evaluation is performed against the [TimeMachine-bench](https://arxiv.org/abs/2601.22597) benchmark (EACL 2026).

---

## Layout

- **`graph/`** — LangGraph orchestrator workflow and Deep Agents subagents.
- **`models/`** — Pydantic types (`Blackboard`, `MigrationOutcome`, manifests, patches, reviews).
- **`tools/`** — Filesystem, diff, execution (`run_tests`), knowledge helpers.
- **`system_prompts/`** — Prompt text; see [`system_prompts/README.md`](system_prompts/README.md).
- **`utils/`** — Config, logging, venv setup, budget tracker.
- **`evaluation/`** — TimeMachine runner, metrics, task data.
- **`main.py`** — Builds `MigrationSpec` from `pipeline.toml`, runs `orchestrator_workflow`, returns `MigrationOutcome`.

---

## Pipeline

```
START → baseline_tests → deep_orchestrator → END
```

Inside **`deep_orchestrator`** (Deep Agents + `task` subagents):

1. **Discovery** — `run_code_reviewer` (CodeQL scan, no model) → `OccurrenceManifest`; `web-search-agent` when coverage is partial.
2. **Fix** — `fixer-agent` (compiled subgraph) → `ProposedPatchBatch`.
3. **Review** — `patch-reviewer-agent` → `PatchReview` (prec@1 gate).
4. **Validate** — `run_patch_reviewer` approves patches, then deterministically applies them and runs tests before returning.

Shared state is **`Blackboard`**. Subagent `response_format` JSON is merged from `task` tool messages via [`graph/blackboard_sync.py`](graph/blackboard_sync.py).

Success: `MigrationOutcome(status="success")` when tests pass and patch review approved. Hard caps: `[budget]` in `pipeline.toml` (default 100 LLM calls, 5 fixer iterations).

---


### Code reviewer

`run_code_reviewer` is a CodeQL scan of the target repo, no model involved: every use of every changed package, each row marked `api_status` `removed` / `kept` / `unknown` against the package's public API at the old and new version (`graph/codeql_code_reviewer.py`, `graph/api_status.py`). When the interpreter itself is upgraded, the stdlib modules the repo imports are scanned too and each use is resolved on both interpreters; only uses the old interpreter accepts and the new one rejects stay in the manifest, as `removed` (`graph/stdlib_scan.py`). After a successful apply the scan is re-run on the patched tree so the orchestrator learns how many `removed` members are still used, independently of the tests. The fixer sees the manifest folded to one line per file and member with its status. An earlier ReAct code-reviewer agent was benchmarked against this scan on TimeMachine-bench and dropped: same pass rate, lower `removed` precision and recall, and about 70% more model calls per task.

## Config

**`pipeline.toml`** (paths relative to the repo root unless noted):

```toml
[project]
source_repo = "my_project"
target_repo = "migration_output"

[sbom]
source = "resources/sbom-source.json"
target = "resources/sbom-target.json"

[migration]
type = "version"
python_version = "3.12"
max_retries = 5
test_command = "{python} -m pytest -q"

[llm]
provider = "ollama"
model = "qwen3.5:cloud"

[budget]
max_llm_calls = 100
max_fixer_iterations = 5
```

**LLM** — `LLM_PROVIDER` (`ollama` | `vllm` | `openrouter`), `MODEL`, and provider-specific vars (`OLLAMA_BASE_URL`, `OPENAI_API_BASE`, `OPENROUTER_API_KEY`). Defaults in `pipeline.toml` `[llm]`; `.env` overrides. See `.env.example`.

**Environment** — Optional: `MAX_LLM_CALLS`, `MAX_FIXER_ITERATIONS`, LangSmith tracing (`LANGCHAIN_TRACING_V2`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`).

Runs append a timestamped log under **`logs/`**.

---

## Run locally

```bash
uv run python main.py
```

---

## Evaluation

Dataset: `evaluation/data/timemachine-bench-verified.jsonl`.

Per task: clone, benchmark patch, Docker image, `run_pipeline` → `MigrationOutcome`, Docker re-check, diff. Metrics: **pass@1**, **prec@1** (see [`evaluation/README.md`](evaluation/README.md)). JSONL rows include optional `pipeline_*` budget fields.

```bash
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner --limit 3
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner
```

Artifacts: `evaluation/results/run_<timestamp>_<model>.jsonl` and `.metrics.json`.

**Docker stack:** `pypi-timemachine`, `agentic-pipeline`, optional **`ollama`** / **`ollama-pull`**.
