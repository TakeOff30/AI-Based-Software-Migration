# FreshBrew evaluation integration

Docker-backed Maven runner and harness wiring for evaluating the agentic migration
pipeline on the [FreshBrew](https://github.com/mrcabbage972/freshbrew) Java/JDK
benchmark without modifying the FreshBrew submodule.

## Prerequisites (host)

- Docker 24+ with Compose v2
- `.env` with LLM credentials (same as the main pipeline)
- SSH agent with a GitHub key loaded (`ssh-add -l`) for `git@github.com` dataset clones

No host Poetry, uv, JDK, or Maven required.

## Docker-only workflow (recommended)

Build and run via Compose profile `freshbrew`:

```bash
# Smoke test (1 repo from tiny dataset)
docker compose --profile freshbrew run --rm freshbrew-eval \
  /app/.venv/bin/python evaluation/freshbrew_runner.py --jdk 17 --num-examples 1

# Tiny dataset explicitly
docker compose --profile freshbrew run --rm freshbrew-eval \
  /app/.venv/bin/python evaluation/freshbrew_runner.py \
  --jdk 17 \
  --dataset benchmark/freshbrew/data/migration_datasets/tiny_dataset.yaml \
  --num-examples 1 \
  --timeout-seconds 2400
```

The compose stack provides:

| Service | Role |
|---------|------|
| `freshbrew-eval` | Orchestrator: FreshBrew harness + pipeline (`uv`), DooD via `docker.sock` |
| `freshbrew-maven-17` | Temurin 17 + Maven image used by nested `docker run` |
| `freshbrew_m2` (volume) | Shared Maven cache for nested containers |
| `ollama-pull` | LLM model pull (when using Ollama) |

Experiment output is written to `benchmark/freshbrew/data/experiments/` on the host.

### Resume a stopped run

Reuse the experiment path printed on the first run. Completed repos (valid `job_results/<repo>/result.yaml`
with build artifacts) are skipped; failed or interrupted repos are re-run.

```bash
docker compose --profile freshbrew run --rm freshbrew-eval \
  /app/.venv/bin/python evaluation/freshbrew_runner.py \
  --jdk 17 \
  --dataset benchmark/freshbrew/data/migration_datasets/full_dataset.yaml \
  --experiment-name 2026-06-10/20-13-32-intelligent-volhard \
  --timeout-seconds 2400
```

Use the same `--dataset`, `--jdk`, `--agent-config`, and `--num-examples` as the original run.

### Per-job artifacts

Each repo under `job_results/<safe_repo_name>/` should contain:

| File | Content |
|------|---------|
| `result.yaml` | `run_success`, `error`, and (when the agent finished) `build_result` |
| `stdout.log` | Agent/pipeline trajectory (subprocess stdout+stderr for `agentic`) |
| `pipeline_output.json` | Final pipeline JSON outcome when migration ran |
| `build.log` | Maven verify log from FreshBrew post-agent check |
| `diff.patch` | Git diff after migration |
| `stderr.log` | Full error detail when present (summary only in `result.yaml`) |
| `pipeline_outcome` | In `result.yaml`: compact `status`, `abort_reason`, `budget_exceeded`, etc. |

Abort outcomes (fixer budget, tests still failing) are normal pipeline completions — not subprocess crashes. Failed migrations still get `build.log`, `diff.patch`, and `pipeline_output.json`.

Failed and timed-out jobs always get a populated `result.yaml` (upstream FreshBrew left it empty when `migration_result` was missing).

### SSH for dataset clones

FreshBrew clones repos via `git@github.com`. The orchestrator mounts your SSH agent socket:

```bash
eval "$(ssh-agent -s)"
ssh-add ~/.ssh/id_ed25519   # or your GitHub key
docker compose --profile freshbrew run --rm freshbrew-eval ...
```

### DooD bind mounts

Nested `freshbrew-maven` containers bind-mount repo paths using `HOST_PROJECT_ROOT`
(mirrors TimeMachine). Set automatically by Compose to the project directory on the host.

## Images

**Orchestrator** — `evaluation/freshbrew/Dockerfile.orchestrator` (built as `freshbrew-eval` service).

**Per-JDK Maven** — `evaluation/freshbrew/Dockerfile`:

```bash
docker compose --profile freshbrew build freshbrew-maven-17
```

## How it works

Orchestration reuses FreshBrew's `EvalRunner` with two runtime patches:

1. `DockerizedMaven` — Maven compile/verify runs inside `freshbrew-maven:<jdk>`
2. `PipelineWorker` — `agent_type: agentic` spawns the pipeline via in-container `uv run`

For synthetic `java-runtime` upgrades, FreshBrew runs inject a minimal **orchestrator initial user message** via
`MigrationSpec.task_prompt` (`evaluation/freshbrew/orchestrator_task_prompt.py`):
JDK migration objectives, execution rules, how to interpret `total_tests: 0` as a build failure, and
`orchestrator_instructions` for steering the code reviewer toward Maven/JDK build config (`pom.xml`, compiler plugins, baseline errors).
Apply→test workflow, patch-reviewer-when-tests-pass, and tool usage stay in `system_prompts/orchestrator.md`.
The agent config YAML (`config/agentic_default_17.yaml`) only selects `agent_type: agentic` and `target_jdk_version`.
The code reviewer still searches the repository via the LLM (no synthetic manifest bypass).

The FreshBrew per-job timeout defaults to 1800 seconds and can be changed with
`--timeout-seconds` or `FRESHBREW_TIMEOUT_SECONDS`.

Optional coverage guard (inside orchestrator container):

```bash
docker compose --profile freshbrew run --rm freshbrew-eval \
  /app/.venv/bin/python benchmark/freshbrew/java_migration/scripts/migration_cov_guard.py \
  benchmark/freshbrew/data/experiments/<EXPERIMENT_DIR>
```

## Layout

| File | Role |
|------|------|
| `Dockerfile.orchestrator` | FreshBrew harness + pipeline image |
| `Dockerfile` | Per-JDK Temurin + Maven image |
| `docker_utils.py` | Image tags, DooD bind-mount path resolution |
| `dockerized_maven.py` | FreshBrew `Maven` subclass + monkeypatch hook |
| `pipeline_agent.py` | `PipelineAgent` / `PipelineWorker` |
| `orchestrator_task_prompt.py` | FreshBrew orchestrator initial user-task brief |
| `env_validator.py` | Docker + image presence check |
| `runner.py` | Apply patches and invoke `FreshbrewEvalRunner` |
| `result_persistence.py` | Fixed per-job artifact writes and timeout persistence |
| `config/agentic_default_17.yaml` | Agent config with `agent_type: agentic` |

Pipeline-side entry points: `evaluation/freshbrew_adapter.py`, `evaluation/freshbrew_pipeline_entry.py`.
