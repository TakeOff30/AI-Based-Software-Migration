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

Each result row records `model` and `retriever`, and the default results file is named
`run_<timestamp>_<model>_<retriever>.jsonl`. `CODE_RETRIEVER=codeql` (default) runs the
deterministic CodeQL retriever, `CODE_RETRIEVER=llm` the earlier ReAct retriever, so the two
strategies can be run on the same tasks and compared:

```bash
CODE_RETRIEVER=codeql uv run python -m evaluation.timemachine_runner --limit 20
CODE_RETRIEVER=llm    uv run python -m evaluation.timemachine_runner --limit 20
```

The runner resumes: rows whose `repo_name` is already in `--results-jsonl` are skipped.

Besides pass/fail each row records `duration_seconds`, `pipeline_iterations`,
`occurrence_count`, `search_summary` and the retrieved `occurrences` (repo-relative file, `api_path`, `api_status`,
and line range). `evaluation/metrics.py` turns the last one into a **retrieval quality**
score that does not depend on the migrator: an occurrence is relevant when a gold-patch
edit in the same file lies within 3 lines of it; precision is the relevant share of what
was retrieved, recall the share of gold edits that some occurrence points at.

Compare two runs on the tasks both completed:

```bash
uv run python -m evaluation.compare_retrievers \
    --run codeql=evaluation/results/run_<ts>_<model>_codeql.jsonl \
    --run llm=evaluation/results/run_<ts>_<model>_llm.jsonl --per-task
```

Two more knobs make a variant: `PROMPT_SET=current|legacy` selects the prompts wired for
the CodeQL retriever or the pre-CodeQL set kept under `system_prompts/legacy/`, and
`BENCH_WORKSPACE_DIR` gives each run its own clone directory. Docker image tags are scoped
by `<retriever>_<prompt_set>`, so two variants can run at the same time:

```bash
CODE_RETRIEVER=codeql PROMPT_SET=current BENCH_WORKSPACE_DIR=workspace/repos_a \
    uv run python -m evaluation.timemachine_runner --results-jsonl evaluation/results/a.jsonl &
CODE_RETRIEVER=llm PROMPT_SET=legacy BENCH_WORKSPACE_DIR=workspace/repos_b \
    uv run python -m evaluation.timemachine_runner --results-jsonl evaluation/results/b.jsonl &
```

Each row records `retriever` and `prompt_set`.

A third knob is the ablation `MIGRATOR_BASELINE_IN_PROMPT=0`. It withholds the baseline test
output from the migrator prompt, and with it the `*` marks on manifest rows whose member that
output names. The audit of the CodeQL leg showed pytest's `path.py:NN:` frames already name
the gold file in 68 of 70 manifest tasks, so with the baseline present both retrievers ride the
traceback and score alike. Run a subset of tasks with the switch off for each retriever to
measure what the manifest contributes on its own; rows record `baseline_in_prompt`, and the
`--run` labels of `compare_retrievers` keep the arms apart.

Run benchmarks with `AGENTOPS_API_KEY` unset. AgentOps instruments LangGraph and exports spans
synchronously; three campaign tasks stalled for one to two hours with every thread parked on a
futex and only a half-closed connection to `api.agentops.ai` left, while the model and search
endpoints answered in seconds. Telemetry adds nothing to the evaluation.

`--per-task` adds one line per task (verdict, seconds, occurrences, iterations per run);
`--all-tasks` summarises each file in full instead of restricting to the shared tasks.

### Without Docker (local dev)

```bash
docker compose up pypi-timemachine ollama -d

uv run python -m evaluation.timemachine_runner --limit 3
```

*NOTE*: To validate the migration, the single tasks' container gets executed and automatically runs unit tests. This container is executed by the agents that run on the agentic-pipeline container. The tasks' container is executed by the same Docker deamon running on the main host and needs to "see" the migrated code. To enable this, volumes containing the source and target repo are mounted and shared between the host, the agentic-pipeline container and the single tasks' containers.

---

## Single-agent baseline

The baseline is the single-agent implementation published with TimeMachine-bench, under the `benchmark/timemachine-bench` submodule. It is run with the upstream scripts; the only adaptation is through environment variables, because `agents/src/main/solve_openai.py` builds `ChatOpenAI(model=os.environ["OPENAI_MODEL_NAME"], temperature=0)` with no `base_url` and no `api_key`. Setting `OPENAI_API_BASE` and `OPENAI_API_KEY` therefore redirects it at Ollama, Gemini or OpenRouter unchanged.

`baseline/` holds the env templates and the scoring helpers; it contains no runner.

### Environment

```bash
cp baseline/env/ollama.env.example baseline/env/ollama.env   # or gemini / openrouter
set -a; source baseline/env/ollama.env; set +a
```

`set -a` is required: the client is built at module scope, so the variables must already be exported in the shell that invokes the loop script. A non-empty `OPENAI_API_KEY` is mandatory even for Ollama. Two further settings belong on the **`ollama serve` process**, not the shell, because the OpenAI-compatible endpoint ignores per-request `num_ctx`:

- `OLLAMA_CONTEXT_LENGTH=32768` — the agent's turn runs 15–30k tokens (system prompt, ~10 tool schemas, 5 retained tool observations, 100-line test logs). At a smaller window Ollama drops the head of the prompt together with the tool contract, and the agent degrades into the tool-less retry path, producing a score that measures the setting rather than the agent.
- `OLLAMA_KEEP_ALIVE=-1` — gaps between calls exceed the 5-minute default while test containers run (`CONTAINER_TIMEOUT_SEC=600`).

Verify the redirection before a long run:

```bash
cd benchmark/timemachine-bench/agents && uv sync
uv run python -c "
from langchain_openai import ChatOpenAI
m = ChatOpenAI(model='qwen3:8b', temperature=0)
print(m.client._client.base_url)
print(m.invoke('say hi').content)"
```

If that prints `api.openai.com`, the exports did not reach the process.

### Running

From `benchmark/timemachine-bench/agents`, with `$ROOT` the repo root, `$TASKS` a task JSONL and `$EXP` a fresh experiment directory:

```bash
# once — clones every repo in $TASKS
uv run bash src/runners/setup/run_init.sh -i $TASKS -s $ROOT/baseline/runs/base

# per model
uv run bash src/runners/setup/prepare_experiment.sh -b $ROOT/baseline/runs/base -e $EXP
printf 'y\n' | uv run bash src/runners/main/run_solve_loop_openai.sh -i $TASKS -e $EXP -x $MODEL

# scoring — upstream stays the source of truth; per-repo JSON goes to stdout
uv run bash src/evaluation/loop_get_patch.sh -i $TASKS -e $EXP -b $ROOT/baseline/runs/base
uv run python src/evaluation/calc_metrics.py -i $TASKS -e $EXP | tee $EXP/per_repo.jsonl
```

Operational notes:

- `run_solve_loop_openai.sh` blocks on an interactive prompt; `printf 'y\n' |` satisfies it without disturbing its own `jq | while read` loop.
- **No resume.** `run_init.sh`, `prepare_experiment.sh` and `run_solve_loop_openai.sh` all refuse a non-empty output directory. Moving `log/` aside is wrong, since finished repos would re-run against trees the previous attempt already modified. Recover with a fresh experiment directory and a shorter task file (see `baseline.remaining_tasks` below).
- **Strictly sequential, including across models.** The loop tags images `<repo>_new` and `utils/tools.py` runs `docker run --name <repo>_new` with no `--rm`, so two concurrent runs on one repo collide. `docker builder prune --force` after every repo also wipes the shared build cache.
- Run `docker rm -f <repo>_new` before re-attempting a killed run: a stale container makes the next `docker run --name` exit 125, and the agent burns all 10 test executions on a phantom failure.
- Reuse this repo's `pypi-timemachine` from `docker-compose.yml`; the submodule's `compose.yaml` declares the same container name and port and will conflict.
- Grep the `run_init.sh` output for `Failed to apply patches` — `03_apply_patches.sh` swallows those failures.
- `prepare_experiment.sh` copies every cloned repo per experiment directory; check free disk before queueing attempts.

### Scoring and comparison

`calc_metrics.py` writes only an overall `{"pass@1", "prec@1"}`, so the difficulty breakdown is regrouped from its per-repo stdout:

```bash
uv run python -m baseline.report -i $TASKS -e $EXP --label "qwen3.6:35b"
```

Pass `-e` more than once to merge a campaign that was resumed into fresh directories. `--from-artifacts` recomputes pass/prec from `flag/`, `diff_patch/main/` and `asset/gold_patch/` instead, for when `calc_metrics.py` aborts — it opens every repo's log and patch unguarded, so one failed docker build takes the whole scoring run down.

Resume a killed campaign:

```bash
uv run python -m baseline.remaining_tasks -i $TASKS -e $EXP > baseline/runs/remaining.jsonl
```

A repo counts as finished only if its log contains one of the agent's terminal markers, so a log cut short by a kill is re-run.

Side by side against the multi-agent harness, matched by label:

```bash
uv run python -m baseline.compare -i $TASKS \
    --baseline "Gemini 3.1 Pro=$EXP" \
    --mas "Gemini 3.1 Pro=evaluation/results/run_<ts>_gemini-3.1-pro.jsonl"
```

Both arms are scored with the same definitions — pass@1 is a test container exiting 0, prec@1 is the overlap of edited source lines with the gold patch, and both denominators are the task count, matching upstream's `total_repos`.

### Differences between the two systems

These are inherent to the baseline and cannot be changed without modifying the submodule; state them wherever the comparison is published.

- The baseline hardcodes `temperature=0`; the pipeline's nodes use 0.1.
- Iteration budgets differ: `MAX_LLM_CALLS=100` / `MAX_TEST_EXECUTIONS=10` against `max_retries=5`.
- `timemachine_runner` only runs the Docker re-check when the pipeline claims success, so a run whose tests pass but whose validator aborts scores 0 where the baseline would score 1.
- The pipeline's verification runs `--user uid:gid`; the baseline's `execute_tests` runs as root. This is the `Permission denied: '*.pyc'` failure mode in the older result files.
- `task_loader.prepare_task_repo` applies `task["patch"]` only, never `task["test_patch"]`, so one verified task (`Arkenan/fiuba_opiniones_de_curso`) runs against the wrong test suite on the pipeline side.
- `gpt-oss`: upstream's `reasoning_effort` handling exists only on the Bedrock path. If the model emits reasoning prose without a tool call, five consecutive such turns abort the repo and it will look like a model failure rather than an infrastructure one.