# Evaluation

This module runs the agentic migration pipeline against the **TimeMachine-bench** benchmark and computes evaluation metrics.

## Credits

The dataset (`evaluation/data/timemachine-bench-verified.jsonl`) and the evaluation methodology are taken from:

> **TimeMachine-bench: A Benchmark for Evaluating Model Capabilities in Repository-Level Migration Tasks**
> Fujii, Ryo and Morishita, Makoto and Yano, Kazuki and Suzuki, Jun
> EACL 2026 (Main Conference)
> https://arxiv.org/abs/2601.22597

```bibtex
@inproceedings{fujii-etal-2026-timemachine-bench,
    title     = {{TimeMachine-bench: A Benchmark for Evaluating Model Capabilities in Repository-Level Migration Tasks}},
    author    = {Fujii, Ryo and Morishita, Makoto and Yano, Kazuki and Suzuki, Jun},
    year      = {2026},
    booktitle = {Proceedings of the 19th Conference of the European Chapter of the Association for Computational Linguistics (Volume 1: Long Papers)},
    pages     = {8233--8264}
}
```

The `pass@1` / `prec@1` metric implementations in `metrics.py` are adapted from
[`agents/src/evaluation/calc_metrics.py`](https://github.com/tohoku-nlp/timemachine-bench) in the original repository.

---

## Running the evaluation

### Prerequisites

- Docker 24.0+ with Compose v2
- A `.env` file with `MODEL`, `OLLAMA_MODEL`, and any required API keys

### Start the stack

```bash
export UID GID
docker compose up -d
```

### Run the benchmark

```bash
# Smoke test (3 tasks)
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner --limit 3

# Full benchmark
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner
```

Metrics are computed automatically at the end of each run and saved alongside the results in `evaluation/results/` as `<run_file>.metrics.json`.

Each JSONL row includes optional pipeline budget fields (`pipeline_llm_calls`, `pipeline_fixer_iterations`, `pipeline_budget_exceeded`, etc.) for later analysis; `evaluation/metrics.py` does not use them for pass@1 / prec@1.

### Benchmark harness details

- **Patch apply:** TimeMachine task patches use full repo-relative paths (e.g. `docs/requirements.txt`, `.github/workflows/requirements.txt`). `evaluation/task_loader.py` applies them with `git apply -p0` so nested paths are not stripped incorrectly.
- **Poetry Docker builds:** When a task Dockerfile injects a PyPI mirror block into `pyproject.toml` (`[[tool.poetry.source]]`), `timemachine_runner` inserts `poetry lock --no-interaction` after that step and before the setup script so `poetry install` does not fail on lock drift.

### Without Docker (local dev)

```bash
docker compose up pypi-timemachine ollama -d

uv run python -m evaluation.timemachine_runner --limit 3
```

*NOTE*: To validate the migration, the single tasks' container gets executed and automatically runs unit tests. This container is executed by the agents that run on the agentic-pipeline container. The tasks' container is executed by the same Docker deamon running on the main host and needs to "see" the migrated code. To enable this, volumes containing the source and target repo are mounted and shared between the host, the agentic-pipeline container and the single tasks' containers.

## Comparing the two code reviewers

`CODE_RETRIEVER=codeql` (default) or `CODE_RETRIEVER=llm` selects how the orchestrator's
`run_code_reviewer` finds call sites; every row also carries `api_status` from the package's API at
both versions. Docker image tags and the clone directory are scoped by `orchestrator_<retriever>`
(`BENCH_WORKSPACE_DIR` overrides the directory), so two variants can run in parallel:

```bash
CODE_RETRIEVER=codeql BENCH_WORKSPACE_DIR=workspace/repos_a \
    uv run python -m evaluation.timemachine_runner --limit 20 --results-jsonl evaluation/results/orch_codeql.jsonl &
CODE_RETRIEVER=llm BENCH_WORKSPACE_DIR=workspace/repos_b \
    uv run python -m evaluation.timemachine_runner --limit 20 --results-jsonl evaluation/results/orch_llm.jsonl &
```

Each task runs in a child process killed after `BENCH_TASK_TIMEOUT_SECONDS` (default 3600); the
runner sleeps through OpenRouter's daily free-tier quota and retries the same task. Rows record
`pipeline: orchestrator`, `retriever`, `duration_seconds`, the orchestrator's `pipeline_*` budget
fields, `pipeline_remaining_removed` (CodeQL arm: `removed` members still used after the last
rescan), `occurrence_count`, `search_summary` and the repo-relative `occurrences` of the reviewer's
manifest (with `api_path` and `api_status`), so `evaluation.metrics.compute_retrieval_quality` can score the manifest
against the gold patch (`precision`, `recall`, `removed_precision`, `removed_recall`). The comparison table prints those together with `removed rows`, `mean llm calls` and the per-task calls and removed-row counts, so reviewer signal and cost sit side by side.
Builtin tasks (`related_modules` contains `builtin`) put `python: <old> -> <new>` into the SBOM diff;
with the CodeQL reviewer that triggers the stdlib scan, and the rows it keeps count as `removed`
leads in `removed_precision` / `removed_recall`. The post-apply rescan only exists for the CodeQL
variant, so the two arms differ in that step as well as in the reviewer.
Compare runs with:

```bash
uv run python -m evaluation.compare_retrievers --run codeql=evaluation/results/orch_codeql.jsonl --run llm=evaluation/results/orch_llm.jsonl --per-task
```

The task loader applies the benchmark's `patch` and `test_patch` with `git apply -p0`, and the
pytest `--lf` cache is cleared before every test run so the final Docker verification executes the
whole suite. Run benchmarks with `AGENTOPS_API_KEY` unset and `PIPELINE_PROJECT_ROOT` pointing at the
checkout when running outside the compose container.
