# T1b — Candidate retrieval for PraisonAI

Repository [MervinPraison/PraisonAI](https://github.com/MervinPraison/PraisonAI) at `dbcd36edce120a3f66d11c006561ef537a1b1ac7` (2026-03-26), outgoing library `litellm` 1.82.6.

## Run

- Code: `candidate_retrieval.main` on branch `recon-pipeline` at `426dd47ba287d35cbdd52c4206278f95fd3b00e9`, CodeQL 2.27.0 on the host (`~/tools/codeql`).
- Command: `python -m candidate_retrieval.main pypi <checkout> litellm 1.82.6 --mode record --snapshot-id t1b-praisonai --snapshot-dir data/candidate_retrieval/t1b3 --data-dir data/priors`.
- Model for API mapping: `deepseek/deepseek-v4-flash` through OpenRouter (default provider routing), 90 calls, 2026-10-17T09:33Z to 2026-10-17T10:08Z, errors: 0.
- Lookups (PyPI, Libraries.io, deps.dev, OSV, Scorecard) ran live on 2026-10-17, so versions are today's, not the base date's. Recorded store and log: `data/candidate_retrieval/t1b3/` in the main checkout (git-ignored). Result JSON: `candidates_praisonai.json` next to this file.
- CodeQL rows for `litellm` over the whole repository (tests included): 1038. The subject's scope is narrower (`praisonaiagents/llm/llm.py`, 88 sites), so API coverage here is measured against far more litellm features (batches, files, fine-tuning, assistants, ...) than the migration has to replace.
- Two earlier attempts in Docker were killed for memory while fetching the API surface of `transformers` 5.20.1 (a candidate); a third hung on OpenRouter with `:floor` routing. This run is the first complete one.

## Candidates that passed the gate (9, ranked, lower security score is safer)

| Rank | Candidate | Kind | Relation | API coverage | Security score | added_dependencies | Scorecard maintained / code_review / security_policy | What it is |
|---|---|---|---|---|---|---|---|---|
| 1 | `litellm` 1.88.6 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 2 | `litellm` 1.89.7 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 3 | `litellm` 1.90.7 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 4 | `litellm` 1.91.5 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 5 | `litellm` 1.92.2 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 6 | `litellm` 1.93.2 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 7 | `litellm` 1.94.3 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 8 | `litellm` 1.95.1 | version | VERSION_UPGRADE | 0.53 | 2.00 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 9 | `litellm` 1.96.2 | version | VERSION_UPGRADE | 0.53 | 3.50 | 2 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |

## Candidates the gate dropped (83)

- litellm-proxy-extras: API coverage 0.01 below 0.20
- litellm-enterprise: API coverage 0.01 below 0.20
- portkey-ai: API coverage 0.08 below 0.20
- langchain-arcade: API coverage 0.00 below 0.20
- litellm-core: API coverage 0.00 below 0.20
- litellm-dev: API coverage 0.00 below 0.20
- vllm-sr-sim: API coverage 0.00 below 0.20
- litellm-haystack: depends on litellm itself; API coverage 0.00 below 0.20
- amp-instrumentation: API coverage 0.00 below 0.20
- langchain: API coverage 0.00 below 0.20
- langchain-core: API coverage 0.02 below 0.20
- langchain-openai: API coverage 0.00 below 0.20
- langchain-anthropic: API coverage 0.00 below 0.20
- langchain-text-splitters: API coverage 0.00 below 0.20
- langchain-ollama: API coverage 0.00 below 0.20
- langchain-huggingface: API coverage 0.00 below 0.20
- strands-agents: API coverage 0.00 below 0.20
- claude-agent-sdk: API coverage 0.00 below 0.20
- lfx-azure: API coverage 0.00 below 0.20
- langextract-azureopenai: API coverage 0.00 below 0.20
- slidedeckai: depends on litellm itself; API coverage 0.00 below 0.20
- co-op-translator: API coverage 0.01 below 0.20
- strands-agents-tools: API coverage 0.00 below 0.20
- mypy-boto3-bedrock: API coverage 0.00 below 0.20
- endstone: API coverage 0.00 below 0.20
- types-aiobotocore-bedrock: API coverage 0.00 below 0.20
- hindsight-agentcore: API coverage 0.00 below 0.20
- strands-harness: API coverage 0.02 below 0.20
- pycognito: API coverage 0.01 below 0.20
- razorpay: API coverage 0.00 below 0.20
- serverless-wsgi: API coverage 0.00 below 0.20
- dcc-mcp-server: API coverage 0.00 below 0.20
- py3amf: API coverage 0.00 below 0.20
- langgraph: API coverage 0.02 below 0.20
- mlflow: API coverage 0.05 below 0.20
- langchain-litellm: depends on litellm itself; API coverage 0.00 below 0.20
- datafog: API coverage 0.01 below 0.20
- promptulate: depends on litellm itself; API coverage 0.01 below 0.20
- hindsight-litellm: depends on litellm itself; API coverage 0.03 below 0.20
- transformers: API coverage 0.03 below 0.20
- datasets: API coverage 0.01 below 0.20
- fastmcp: API coverage 0.01 below 0.20
- mcp: API coverage 0.01 below 0.20
- paritok: API coverage 0.02 below 0.20
- nadirclaw: depends on litellm itself; API coverage 0.01 below 0.20
- llm-proxy-server: API coverage 0.00 below 0.20
- oai-proxy: API coverage 0.00 below 0.20
- inference-proxy: API coverage 0.00 below 0.20
- mlflow-skinny: API coverage 0.00 below 0.20
- arize-phoenix: API coverage 0.00 below 0.20
- arize-phoenix-otel: API coverage 0.00 below 0.20
- opentelemetry-instrumentation-anthropic: API coverage 0.00 below 0.20
- opentelemetry-instrumentation-openai: API coverage 0.00 below 0.20
- clearml: API coverage 0.02 below 0.20
- composio-langchain: API coverage 0.00 below 0.20
- composio: API coverage 0.01 below 0.20
- dcc-mcp-core: API coverage 0.00 below 0.20
- zebbern-kali-mcp: API coverage 0.00 below 0.20
- arcade-ai: API coverage 0.00 below 0.20
- openai: API coverage 0.08 below 0.20
- nya-proxy: API coverage 0.00 below 0.20
- openai-forward: API coverage 0.01 below 0.20
- freellmpool: API coverage 0.00 below 0.20
- ai-forward: API coverage 0.00 below 0.20
- ruff: API coverage 0.00 below 0.20
- polars: API coverage 0.01 below 0.20
- selenium: API coverage 0.01 below 0.20
- orjson: API coverage 0.00 below 0.20
- flatbuffers: API coverage 0.00 below 0.20
- qiskit: API coverage 0.01 below 0.20
- chromadb: API coverage 0.02 below 0.20
- watchfiles: API coverage 0.00 below 0.20
- pydantic-core: API coverage 0.00 below 0.20
- finclip-openskills: API coverage 0.00 below 0.20
- tuffcli: API coverage 0.00 below 0.20
- githubv3py: API coverage 0.00 below 0.20
- mathix: API coverage 0.00 below 0.20
- aluratemp-matheusnascimento: API coverage 0.00 below 0.20
- langchain-google-genai: API coverage 0.01 below 0.20
- langchain-google-community: API coverage 0.02 below 0.20
- langchain-google-vertexai: API coverage 0.02 below 0.20
- agentmake: API coverage 0.00 below 0.20
- genkit-vertexai: API coverage 0.00 below 0.20
