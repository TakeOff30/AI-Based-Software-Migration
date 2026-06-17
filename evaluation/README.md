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

**prec@1 diff parsing:** `agent_diff` is captured with `git diff` (paths like `a/foo.py`); gold patches use repo-relative paths (`foo.py`). Metrics normalize both before line-level comparison.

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

---

## FreshBrew (Java JDK migration)

The [FreshBrew](https://github.com/mrcabbage972/freshbrew) benchmark submodule lives at
`benchmark/freshbrew/`. Unlike TimeMachine, we **reuse FreshBrew's own harness**
(`EvalRunner`, `Worker`, `MavenBuildVerifier`, metrics, coverage guard) and plug the
agentic pipeline in as a new `agent_type: agentic` agent.

See [`evaluation/freshbrew/README.md`](freshbrew/README.md) for full details.

### Prerequisites (host)

- Docker Compose
- `.env` with LLM credentials
- SSH agent with GitHub key (for dataset repo clones)

### Run (Docker-only)

```bash
eval "$(ssh-agent -s)" && ssh-add   # once per session

docker compose --profile freshbrew run --rm freshbrew-eval \
  /app/.venv/bin/python evaluation/freshbrew_runner.py --jdk 17 --num-examples 1
```

FreshBrew writes experiment output under `benchmark/freshbrew/data/experiments/` with
per-repo `result.yaml`, `diff.patch`, and aggregate `metrics.yaml`.