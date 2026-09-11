# Candidate retrieval

Find substitute **dependencies** for a Python project: other libraries *or* a safer/different **version of the same library**.

## Input

| Field | Description |
|-------|-------------|
| `target_repo` | Path to the codebase |
| `library_name` | Dependency name (e.g. `pandas`) |
| `library_version` | Version currently in use (e.g. `1.5.3`) |

## Output

JSON with a `candidates` list. Each entry has `name`, optional `version`, `sources`, and `rationale`:

- **Different library** — `name` is another package; `version` if known
- **Same library, different version** — `name` matches the input dependency; `version` is the suggested target (not the current one)

The pipeline does not guarantee safety; rationales are hints for downstream review.

## Pipeline

1. **CodeQL** — how this library is used in the repo. Rows carry named columns
   (`filePath`, `startLine`, `endLine`, `memberName`); `codeql_analysis.py` is shared
   with the migration pipeline's `graph/code_retriever_node.py`.
2. **Keyword extractor (LLM)** — search terms and queries (uses name + version)
3. **Libraries.io** — related packages (deterministic)
4. **Orchestrator (Deep Agents)** — delegates `library_search` subagents via the `task` tool with rich prompts; decides when web evidence is sufficient; merges Libraries.io and web results
5. **Fallback** — if step 4 fails to produce structured output, merges Libraries.io with any web findings the orchestrator did collect

## Run

```bash
uv run python -m candidate_retrieval.main <repo_path> <library_name> <library_version>
```

Example: `uv run python -m candidate_retrieval.main ./app pandas 1.5.3`

Dev without CodeQL: `--mock-queries`

Needs Ollama (`MODEL`, `OLLAMA_BASE_URL`). Optional: `LIBRARIES_IO_API_KEY`.

## Docker (includes CodeQL)

Build from the repo root:

```bash
docker build -f candidate_retrieval/Dockerfile -t candidate-retrieval .
```

Run against a mounted repo (Ollama on the host at port 11435):

```bash
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11435 \
  -e MODEL=gemma4:31b-cloud \
  -e LIBRARIES_IO_API_KEY \
  -v "$(pwd)/workspace:/workspace" \
  candidate-retrieval \
  /workspace/repos/source/brmc__shortbus watchdog 0.8.3
```

CodeQL artifacts are written under `/app/codeql_analysis` inside the container.
