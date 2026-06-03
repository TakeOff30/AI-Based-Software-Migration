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
  --num-examples 1
```

The compose stack provides:

| Service | Role |
|---------|------|
| `freshbrew-eval` | Orchestrator: FreshBrew harness + pipeline (`uv`), DooD via `docker.sock` |
| `freshbrew-maven-17` | Temurin 17 + Maven image used by nested `docker run` |
| `freshbrew_m2` (volume) | Shared Maven cache for nested containers |
| `ollama-pull` | LLM model pull (when using Ollama) |

Experiment output is written to `benchmark/freshbrew/data/experiments/` on the host.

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
| `env_validator.py` | Docker + image presence check |
| `runner.py` | Apply patches and invoke `EvalRunner` |
| `config/agentic_default_17.yaml` | Agent config with `agent_type: agentic` |

Pipeline-side entry points: `evaluation/freshbrew_adapter.py`, `evaluation/freshbrew_pipeline_entry.py`.
