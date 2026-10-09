# Evaluation

This module runs the agentic migration pipeline against the **TimeMachine-bench** benchmark and computes evaluation metrics.

A second evaluation, the **case study** on a few real repositories with cost, retry and security metrics, lives in [`case_study/`](case_study/README.md). Its design is in `CASE_STUDY_PLAN.md` at the repository root.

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
- A `.env` file with `LLM_PROVIDER`, `MODEL`, and provider-specific settings (`OLLAMA_*` for Ollama, `OPENROUTER_API_KEY` for OpenRouter, etc.; see `.env.example`)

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

**prec@1** compares edited source line numbers in `agent_diff` (git format) against `gold_patch` (unified diff); git `a/` / `b/` path prefixes are stripped so paths align with gold.

Recompute metrics after a run:

```bash
uv run python -m evaluation.metrics evaluation/results/<run>.jsonl evaluation/results/<run>.metrics.json
```

### Benchmark harness details

- **Patch apply:** TimeMachine task patches use full repo-relative paths (e.g. `docs/requirements.txt`, `.github/workflows/requirements.txt`). `evaluation/task_loader.py` applies them with `git apply -p0` so nested paths are not stripped incorrectly.
- **Poetry Docker builds:** When a task Dockerfile injects a PyPI mirror block into `pyproject.toml` (`[[tool.poetry.source]]`), `timemachine_runner` inserts `rm -f poetry.lock && poetry lock --no-interaction` after that step and before the setup script so `poetry install` does not fail on an empty legacy lock file.
- **Post-pipeline verification:** Skipped when the pipeline already reported `tests_passed` (same `docker run` would run twice otherwise).

### Without Docker (local dev)

```bash
docker compose up pypi-timemachine ollama -d

uv run python -m evaluation.timemachine_runner --limit 3
```

*NOTE*: To validate the migration, the single tasks' container gets executed and automatically runs unit tests. This container is executed by the agents that run on the agentic-pipeline container. The tasks' container is executed by the same Docker deamon running on the main host and needs to "see" the migrated code. To enable this, volumes containing the source and target repo are mounted and shared between the host, the agentic-pipeline container and the single tasks' containers.

## Benchmark runs and their metrics

`BENCH_VARIANT` labels a run: it names the Docker image tags and the default results file, and
`BENCH_WORKSPACE_DIR` gives it its own clones, so two configurations (a prompt ablation, say) can
run in parallel without colliding:

```bash
BENCH_VARIANT=orchestrator BENCH_WORKSPACE_DIR=workspace/repos_a \
    uv run python -m evaluation.timemachine_runner --limit 20 --results-jsonl evaluation/results/run_a.jsonl &
BENCH_VARIANT=baseline_off BENCH_WORKSPACE_DIR=workspace/repos_b \
    uv run python -m evaluation.timemachine_runner --limit 20 --results-jsonl evaluation/results/run_b.jsonl &
```

`--agent-migrates-tests` runs only the 19 tasks that ship a `test_patch`, leaves it unapplied and
sets `test_edit_policy = "harness_only"`: the migrator migrates the test harness itself, every
test edit is oracle-checked against the untouched source clone, and the benchmark's `test_patch`
is the reference for those edits. Rows carry `agent_migrates_tests`.

Each task runs in a child process killed after `BENCH_TASK_TIMEOUT_SECONDS` (default 3600); the
runner sleeps through OpenRouter's daily free-tier quota and retries the same task. Rows record
`pipeline: orchestrator`, `variant`, `duration_seconds`, the orchestrator's `pipeline_*` budget
fields, `pipeline_remaining_removed` (`removed` members still used after the last rescan),
`pipeline_test_edit_policy`, `pipeline_test_edit_summary` and `pipeline_test_edits` (every
test-file patch the test-edit gate saw, with verdict, reasons and diff; the `agent_diff` column
excludes test files, so these fields are the only record of test edits),
`occurrence_count`, `search_summary` and the repo-relative `occurrences` of the reviewer's manifest
(with `api_path` and `api_status`), so `evaluation.metrics.compute_retrieval_quality` can score the
manifest against the gold patch (`precision`, `recall`, `removed_precision`, `removed_recall`).
Builtin tasks (`related_modules` contains `builtin`) put `python: <old> -> <new>` into the SBOM diff,
which triggers the stdlib scan; the rows it keeps count as `removed` leads.

`compare_retrievers` prints any two runs side by side — it was written for the CodeQL-versus-agent
comparison and works for any pair that differs in one setting:

```bash
uv run python -m evaluation.compare_retrievers --run a=evaluation/results/run_a.jsonl --run b=evaluation/results/run_b.jsonl --per-task
```

It reports pass@1, prec@1, retrieval precision/recall, `removed rows` with their precision and
recall, `mean llm calls` and per-task calls and removed-row counts, so signal and cost sit side by
side. Runs are compared on the tasks both completed.

The task loader applies the benchmark's `patch` and `test_patch` with `git apply -p0`, and the
pytest `--lf` cache is cleared before every test run so the final Docker verification executes the
whole suite. Run benchmarks with `AGENTOPS_API_KEY` unset and `PIPELINE_PROJECT_ROOT` pointing at the
checkout when running outside the compose container.
