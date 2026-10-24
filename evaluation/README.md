# Evaluation

This module runs the migration pipeline on the TimeMachine-bench benchmark and computes its metrics. The dataset is `data/timemachine-bench-verified.jsonl`: 100 verified tasks, each one a Python repository whose dependencies were upgraded, with the benchmark's Dockerfile, the patch that sets up the migration and the gold patch a developer wrote.

The second evaluation, the case study comparing the pipeline with Gemini CLI on dspy and DolphinScheduler, lives in [`case_study/`](case_study/README.md).

## How a task runs

`timemachine_runner.py` handles one task at a time:

1. Clone the repository at the task's commit into `workspace/repos/source/`, copy it to `workspace/repos/target/` and apply the benchmark's `patch` and `test_patch` to the copy with `git apply -p0`. The paths in these patches are literal, as in the upstream harness.
2. Commit the patched state, so the agent's changes can later be diffed against it.
3. Build the task's Docker image. Packages come from the `pypi-timemachine` service, a PyPI mirror frozen at a snapshot date. When the task's Dockerfile injects the mirror into `pyproject.toml`, the runner deletes `poetry.lock` and runs `poetry lock` right after that step, so `poetry install` resolves against the mirror.
4. Build a `MigrationSpec` of type `version` whose test command is `docker run` of that image with the target clone mounted, and run the pipeline in a child process. The child is killed after `BENCH_TASK_TIMEOUT_SECONDS` (default 3600).
5. If the pipeline reported success, clear the test caches and run the image once more on the patched clone. This re-check fails after 600 seconds, the same limit the benchmark's own single agent baseline uses.
6. Record the diff of the `.py` files the agent changed, test files excluded, and remove the clones and the image.

Tests run as root, like in the upstream harness, because the task images are built as root and some test scripts write into them. After the pipeline, and again before the image is removed, the runner gives the clone back to the current user with a `chown` run inside the task image.

## Running the benchmark

The runner needs Docker, the CodeQL CLI on `PATH` and a `.env` with the model settings (see the root README). Start the frozen PyPI mirror (add `ollama` to the command if the model runs in the compose Ollama):

```bash
docker compose up -d pypi-timemachine
```

Then run a few tasks, or all of them:

```bash
uv run python -m evaluation.timemachine_runner --limit 3
uv run python -m evaluation.timemachine_runner
```

The compose file also defines an `agentic-pipeline` service for running the same command in a container. Its image (`Dockerfile`) does not copy `candidate_retrieval/` and does not install CodeQL, both of which the code reviewer needs, so at the moment the runner is started from the host.

Options:

- `--limit N`: run only the first N tasks.
- `--results-jsonl PATH`: append to this file and skip the tasks it already holds. Rerunning the same command resumes an interrupted run.
- `--tasks-jsonl PATH`: run another task file in the same format, for example a subset rerun with a higher `BENCH_TASK_TIMEOUT_SECONDS`.
- `--agent-migrates-tests`: run only the 19 tasks that ship a `test_patch`, leave it unapplied and set `test_edit_policy = "harness_only"`. The migrator then migrates the test harness itself, and the benchmark's `test_patch` is the reference for those edits.

`BENCH_VARIANT` labels a run: it goes into the Docker image tags and the default results file name. `BENCH_WORKSPACE_DIR` gives the run its own clone folder. Together they let two configurations run in parallel without removing each other's clones or images:

```bash
BENCH_VARIANT=a BENCH_WORKSPACE_DIR=workspace/repos_a \
    uv run python -m evaluation.timemachine_runner --limit 20 --results-jsonl evaluation/results/run_a.jsonl &
BENCH_VARIANT=b BENCH_WORKSPACE_DIR=workspace/repos_b \
    uv run python -m evaluation.timemachine_runner --limit 20 --results-jsonl evaluation/results/run_b.jsonl &
```

Two provider limits are handled by the runner instead of being recorded as failures:

- When OpenRouter's daily free tier quota runs out, the runner waits until it resets and retries the same task.
- When OpenRouter reports exhausted credits (HTTP 402) or the Gemini API an exhausted quota, the runner prints `CREDITS EXHAUSTED`, exits with code 3 and writes no row for that task.

## Output

Without `--results-jsonl`, results go to `evaluation/results/run_<timestamp>_<model>_<variant>.jsonl`, one row per task. At the end of the run the metrics are written next to it as `<run>.metrics.json`.

A row holds:

- the task: `repo_name`, `difficulty`, `related_modules`, `test_files`;
- the run: `model`, `variant`, `duration_seconds`, `timed_out`, `error`, `infra_ok`;
- the result: `migration_succeeded` (the pipeline's own verdict), `docker_recheck_passed` and the re-check output, `agent_diff` and `gold_patch`;
- the pipeline's figures: `pipeline_status`, `abort_reason`, `pipeline_llm_calls`, `pipeline_input_tokens`, `pipeline_output_tokens`, `pipeline_fixer_iterations` and the other `pipeline_*` fields;
- the code reviewer's manifest: `occurrence_count`, `search_summary` and the repo-relative `occurrences` with their `api_path` and `api_status`;
- the test edits: `pipeline_test_edit_policy`, `pipeline_test_edit_summary` and `pipeline_test_edits`. `agent_diff` leaves test files out, so these fields are the only record of what the agents did to the tests.

A task killed by the timeout has `timed_out: true`, `duration_seconds` equal to the limit and no `pipeline_*` fields, since the killed child returns no outcome.

## Metrics

`metrics.py` computes the metrics. pass@1 and prec@1 are adapted from the original repository's `calc_metrics.py`.

- **pass@1**: the share of all tasks whose Docker re-check passed. The re-check runs only when the pipeline reported success, so a task counts only if the pipeline claimed success and the benchmark's own test run agrees. It is also broken down by difficulty and by related module.
- **prec@1**: for each task with both an agent diff and a gold patch, the share of source lines the agent edited that the gold patch also edits, averaged over those tasks. The `a/` and `b/` prefixes of git diffs are stripped so the paths match the gold patch.
- **Retrieval quality**: how well the code reviewer's manifest points at the lines the gold patch edits, independent of whether the fix worked. A manifest row is relevant when a gold edit in the same file lies within 3 lines of it. `precision` is the share of relevant rows, averaged over tasks with a non-empty manifest. `recall` is the share of gold edits that some row covers, averaged over tasks whose gold patch edits a non-test file. `removed_precision` and `removed_recall` are the same figures for the rows marked `removed` only.

`summarize_run` adds the counts `total`, `passed`, `errors` and `timeouts` (an error row that timed out is counted only under `timeouts`), and the means of duration, iterations, LLM calls, input and output tokens and manifest size.

Recompute the metrics of a results file:

```bash
uv run python -m evaluation.metrics evaluation/results/<run>.jsonl evaluation/results/<run>.metrics.json
```

Compare two or more runs that differ in one setting, on the tasks all of them completed:

```bash
uv run python -m evaluation.compare_retrievers --run a=evaluation/results/run_a.jsonl --run b=evaluation/results/run_b.jsonl --per-task
```

It prints pass@1, prec@1, errors, the retrieval figures, the mean LLM calls and the mean time per task side by side. `--all-tasks` summarises each file in full instead, and `--per-task` adds one line per task.

## Credits

The dataset and the evaluation method come from:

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

The pass@1 and prec@1 implementations follow [`agents/src/evaluation/calc_metrics.py`](https://github.com/tohoku-nlp/timemachine-bench) in the original repository.
