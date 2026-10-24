# Agentic Library Migration Pipeline

This project is an agentic pipeline that migrates a codebase from one set of dependencies to another. The input is the CycloneDX SBOM of the source repository and the SBOM the repository should have after the migration. The pipeline diffs the two SBOMs, finds every use of the changed packages in the code, writes and reviews patches, and checks the result by running the repository's tests.

Two kinds of migration are supported:

- `version`: the same library moves to a new version (or the interpreter moves to a new Python version).
- `substitution`: one or more libraries are replaced by others, for example `litellm` by `any-llm-sdk`.

The pipeline works on Python (PyPI) and Java (Maven) repositories. It is evaluated in two ways: on the TimeMachine-bench benchmark ([`evaluation/`](evaluation/README.md)) and in a case study on two real repositories ([`evaluation/case_study/`](evaluation/case_study/README.md)).

## Repository layout

- `benchmark/`: the TimeMachine-bench git submodule and the local patches applied to it ([`benchmark/patches/`](benchmark/patches/README.md)).
- `candidate_retrieval/`: finds substitute dependencies for a project; its CodeQL analysis, ecosystem adapters and snapshot store are also used by the pipeline.
- `evaluation/`: the TimeMachine-bench runner and its metrics, plus the case-study harness in `evaluation/case_study/`.
- `graph/`: the LangGraph workflow, the orchestrator, its subagents and the deterministic nodes ([`graph/README.md`](graph/README.md)).
- `models/`: the Pydantic types shared by the pipeline ([`models/README.md`](models/README.md)).
- `resources/`: the example SBOMs that `pipeline.toml` points at, a Trivy scan and a few reference commands.
- `system_prompts/`: the prompts of the orchestrator and its subagents ([`system_prompts/README.md`](system_prompts/README.md)).
- `tests/`: unit tests of the pipeline and of `candidate_retrieval` ([`tests/README.md`](tests/README.md)).
- `tools/`: the tools the agents call: filesystem, diff, test execution, web search ([`tools/README.md`](tools/README.md)).
- `utils/`: configuration loading, logging, budget tracking and venv setup ([`utils/README.md`](utils/README.md)).

At the root, `main.py` is the entry point, `pipeline.toml` the configuration, and `CHANGELOG.md` the history of what changed and why. `workspace/`, `logs/`, `snapshots/` and `evaluation/results/` are created at runtime and are not tracked.

## How the pipeline works

`main.py` builds a `MigrationSpec` from `pipeline.toml` and runs `orchestrator_workflow` (`graph/orchestrator_graph.py`), a LangGraph graph with three nodes:

```
START -> baseline_tests -> target_library -> deep_orchestrator -> END
```

1. `baseline_tests` runs the test command on the untouched repository and stores the failures, so the agents know what was already broken.
2. `target_library` runs only for a substitution. It reads the public API of the target libraries from the environment the tests run in, so the agents work against the version that is really installed.
3. `deep_orchestrator` is a Deep Agents orchestrator. It decides the order of the steps and calls them as tools:
    - `run_code_reviewer`: a CodeQL scan of the repository, with no model involved. It lists every use of every changed package and marks each one `removed`, `kept` or `unknown` by comparing the package's public API at the old and new version. The result is the `OccurrenceManifest`.
    - `run_web_search`: the `web-search-agent` looks up migration notes for the APIs the manifest marks as changed.
    - `run_fixer`: the `fixer-agent` (a compiled subgraph) reads the manifest and the notes and proposes a `ProposedPatchBatch`.
    - `run_patch_reviewer`: the `patch-reviewer-agent` reviews the batch. On approval the patches are applied deterministically, the CodeQL scan is run again on the patched tree and the tests are run before the tool returns.
    - `read_blackboard_status`: the current state and the remaining budget.

All nodes and agents share one state object, the `Blackboard` (`models/blackboard.py`). The run ends with a `MigrationOutcome`. Its status is `success` when the tests pass after an approved batch, and `abort` otherwise: the budget ran out, the reviewer aborted, the tests still fail, or the run stopped making progress.

## Configuration

`pipeline.toml` describes one migration for `main.py`:

```toml
[project]
source_repo = "workspace/repos/insurapy"
target_repo = "migration_output"

[sbom]
source = "resources/sbom-source.json"
target = "resources/sbom-target.json"

[migration]
type = "version"
python_version = "3.12"
max_retries = 5
test_command = "{python} -m unittest tests.test_mortality"
test_edit_policy = "forbid"

[llm]
provider = "ollama"
model = "nemotron-3-super:cloud"

[budget]
max_llm_calls = 100
max_fixer_iterations = 5
llm_timeout_seconds = 180

[venv]
binary_substitutions = {}
extra_packages = []
```

A few points are not obvious from the file:

- `[project]` paths are resolved against the parent directory of this repository (`utils/pipeline_setup.py`), while `[sbom]` paths are resolved against the repository root.
- On every run the target folder is replaced with a clean copy of the source folder, and a venv is created in `<target>/.venv` with `uv`. `{python}` in `test_command` is replaced with that venv's interpreter.
- `test_edit_policy` is `forbid` (test files are never edited) or `harness_only` (the migrator may migrate test harness code, but edits that change test names, asserts, expected values or skips are reverted).
- `main.py` only reads the fields above, so from `pipeline.toml` it runs `version` migrations. A `substitution` also needs `source_libraries` and `target_libraries`, which the case-study harness sets when it builds the `MigrationSpec` itself.

The model and the budget can be overridden from `.env`. Copy `.env.example` to `.env` and set:

- `LLM_PROVIDER` (`ollama`, `vllm`, `openrouter` or `gemini`) and `MODEL`.
- The provider's own variables: `OLLAMA_BASE_URL`, `OPENAI_API_BASE`, `OPENROUTER_API_KEY` or `GEMINI_API_KEY`.
- `MAX_LLM_CALLS` and `MAX_FIXER_ITERATIONS` to override `[budget]`, and `LLM_TIMEOUT` to override `llm_timeout_seconds`.
- Optionally the LangSmith variables (`LANGCHAIN_TRACING_V2`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`) to trace the run.

`.env.example` lists the remaining knobs (per agent token caps, recursion limits, web-search limits and cache mode) with a comment on each.

## Run locally

The pipeline needs Python 3.11 or later, `uv`, and the CodeQL CLI on `PATH` for the code reviewer. With Ollama, the model must be reachable at `OLLAMA_BASE_URL`.

```bash
uv sync
cp .env.example .env
uv run python main.py
```

Each run writes a timestamped log to `logs/run_<timestamp>.log`, with every node update, agent call and the final `MigrationOutcome`.

`uv sync` also installs the `dev` group, so the tests run with:

```bash
uv run pytest -q
```

## Evaluation

The benchmark evaluation runs the pipeline on the 100 verified tasks of [TimeMachine-bench](https://arxiv.org/abs/2601.22597) and reports pass@1 and prec@1. How to run it and what the metrics mean is in [`evaluation/README.md`](evaluation/README.md).

The case study compares the pipeline with Gemini CLI, used as a single agent, on two real migrations: dspy from `litellm` to `any-llm-sdk`, and DolphinScheduler from fastjson to Gson. It measures success, cost, retries and the security effect of the migration. The design and the commands are in [`evaluation/case_study/README.md`](evaluation/case_study/README.md).
