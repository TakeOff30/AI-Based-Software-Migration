# Candidate retrieval

Given a repo and a Python library name, outputs alternative library candidates as JSON.

## Pipeline

1. **CodeQL** — finds how the library is used in the repo (API/method calls).
2. **Keyword extractor (LLM)** — turns usage into search keywords and web queries.
3. **Libraries.io** — fetches related packages per keyword (HTTP, deterministic).
4. **Orchestrator (Deep Agents)** — for each query, delegates to a `library_search` subagent that runs `web_search`; merges results into a ranked candidate list.
5. **Output** — if step 4 fails or returns nothing, candidates come from Libraries.io only.

## Run

```bash
uv run python -m candidate_retrieval.main <repo_path> <library_name>
```

Dev without CodeQL: add `--mock-queries`.

Needs Ollama (`MODEL`, `OLLAMA_BASE_URL` in `.env`). Optional: `LIBRARIES_IO_API_KEY`.
