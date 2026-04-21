# Agentic Library Migration Pipeline

An agentic pipeline to automatically migrate Python codebases given SBOM of the source repo and the expected SBOM of the target repo in CycloneDX format. It identifies breaking API changes from SBOM diffs, locates affected call sites, generates and applies patches, then validates success by running tests iterating until the test suite passes or retries are exhausted.

Evaluation is performed against the [TimeMachine-bench](https://arxiv.org/abs/2501.07354) benchmark (EACL 2026), which is made of Python repositories with documented migration tasks.

---

## Repository Structure

```
agentic_variant_generation/
├── agents/                    # Sub-agents and orchestrator
│   ├── code_retriever/
│   ├── code_migrator/
│   ├── migration_executor/
│   ├── migration_validator/
│   └── root_agent/
├── models/                    # Pydantic models for pipeline state
│   ├── input_layer/
│   ├── code_retriever/
│   ├── code_migrator/
│   ├── migration_executor/
│   └── migration_validator/
├── tools/                     # Agent tools
│   ├── filesystem.py          # list_files, read_file, grep_pattern, get_imports, parse_ast_calls
│   ├── write_tools.py         # write_file, copy_file, ensure_directory
│   ├── diff_tools.py          # compute_diff, apply_diff
│   ├── knowledge.py           # fetch_changelog, web_search
│   ├── execution.py           # run_tests, run_command
│   └── reporting.py           # save_report, append_report_section
├── system_prompts/            # Markdown instruction templates loaded at runtime
├── utils/
├── evaluation/
│   ├── timemachine_runner.py  # Benchmark loop and Docker orchestration
│   ├── metrics.py             # pass@1 and prec@1 metric computation
│   ├── sbom_adapter.py        # Builds SBOM diffs from benchmark tasks
│   ├── task_loader.py         # Sets up benchmark repos
│   ├── data/                  # JSON with tasks and metadata
│   └── results/
├── tests/
├── resources/                 # SBOM files for local test migrations
├── docker-compose.yml
├── Dockerfile
├── pipeline.toml              # Pipeline configuration (repos, SBOM paths, test command)
├── main.py
└── pyproject.toml
```

State flows through the pipeline as typed Pydantic objects:

```
MigrationSpec → OccurrenceManifest → MigrationPlan → ExecutionReport → ValidationReport
```

---

## Agentic Pipeline

### Architecture

The root agent is a `SequentialAgent` containing a `LoopAgent`:

```
SequentialAgent
└── CodeRetriever
└── LoopAgent (max 5 iterations)
    ├── CodeMigrator
    ├── MigrationExecutor
    └── MigrationValidator
```

### Agents

**CodeRetriever** scans the target repository for affected call sites. It:

- Lists all `.py` files, excluding test files, `__pycache__`, `.venv`, and migration directories
- Filters files by import analysis against SBOM packages
- Also adds Python version-specific stdlib patterns (e.g. `collections.Callable → collections.abc.Callable` for Python 3.10+) even when not explicitly listed in the SBOM
- Greps and parses ASTs to locate precise call sites
- Outputs an `OccurrenceManifest`; short-circuits if no occurrences are found

**CodeMigrator** reads each affected file, looks up correct replacement APIs via `fetch_changelog()` or `web_search()`, and generates patched file content as unified diffs. Outputs a `MigrationPlan`.

**MigrationExecutor** applies the diffs from the `MigrationPlan` to disk via `write_file()` and `apply_diff()`. Guardrails prevent writes to source repo files or test files. Outputs an `ExecutionReport`.

**MigrationValidator** runs the test suite inside Docker, parses test failures into structured `TestFailure` objects, and sets `next_action` to one of:

- `"success"` — all tests pass, loop terminates
- `"retry"` — failures remain, passes failure details back to `CodeMigrator`
- `"abort"` — retry budget exhausted, no new patches attempted, or stall detected

### Configuration

**`pipeline.toml`** controls the pipeline inputs:

```toml
[migration]
source_repo_path = "/path/to/source"
target_repo_path = "/path/to/target"
sbom_before = "resources/sbom_before.json"
sbom_after  = "resources/sbom_after.json"
python_version = "3.12"
max_retries = 5
test_command = "docker run --rm -v {target_path}:/app {image_tag}"
```

**`.env`** controls the LLM:

```
MODEL=ollama_chat/qwen3:8b     # or gemini/..., openrouter/...
OLLAMA_BASE_URL=http://localhost:11434
```

### Callbacks

- `repair_json_output` — handles thinking-model multi-part responses (e.g. Qwen3 `<think>` blocks); extracts the last valid JSON fragment
- `escalate_on_terminal_validation` — terminates the loop when `ValidationReport.next_action` is `"success"` or `"abort"`
- `on_tool_not_found` — recovers gracefully from hallucinated tool names

### Running locally

```bash
# Start frozen PyPI proxy
docker compose up pypi-timemachine -d

# Run pipeline on a single task
uv run python main.py
```

---

## Evaluation

The evaluation harness runs the pipeline against TimeMachine-bench and computes standardized metrics.

### Dataset

`evaluation/data/timemachine-bench-verified.jsonl` — each line is a task with fields including:

| Field                      | Description                                      |
| -------------------------- | ------------------------------------------------ |
| `repo_url`                 | GitHub repository to clone                       |
| `commit_hash`              | Commit to check out                              |
| `patch`                    | Benchmark patch applied before the pipeline runs |
| `gold_patch`               | Expected migration diff (ground truth)           |
| `migration_target_version` | Target Python version                            |
| `dockerfile`               | Image definition with a frozen PyPI snapshot URL |
| `test_type`                | `unittest` or `pytest`                           |
| `difficulty`               | `Easy`, `Medium`, or `Hard`                      |

### Evaluation Loop

For each task:

1. Clone the repo, apply the benchmark patch, and commit the baseline state
2. Build a Docker image with dependencies pinned to the task's PyPI snapshot date
3. Build a `MigrationSpec` from the task metadata and run the agentic pipeline
4. Run the test suite inside Docker against the agent-modified files (volume-mounted over the image's copy)
5. Capture the git diff of all agent changes

### Metrics

**`pass@1`** — fraction of tasks where all tests pass after the agent's migration.

**`prec@1`** — precision of the agent's diff against the gold patch.

Both metrics are stratified by `difficulty` and `related_modules`.

### Running the benchmark

```bash
# Smoke test (3 tasks)
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner --limit 3

# Full benchmark
docker compose run --rm agentic-pipeline uv run python -m evaluation.timemachine_runner
```

Results are written to `evaluation/results/`:

- `run_<timestamp>_<model>.jsonl` — one JSON object per task
- `run_<timestamp>_<model>.metrics.json` — aggregated pass@1 and prec@1

### Docker setup

The evaluation uses three Docker layers:

1. **pypi-timemachine** — frozen PyPI proxy (port 5000) serving packages pinned to snapshot dates
2. **agentic-pipeline** — the pipeline container, with `/var/run/docker.sock` mounted to spawn per-task images
3. **per-task images**
