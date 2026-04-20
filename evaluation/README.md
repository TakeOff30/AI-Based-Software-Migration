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

### Without Docker (local dev)

```bash
docker compose up pypi-timemachine ollama -d

uv run python -m evaluation.timemachine_runner --limit 3
```
