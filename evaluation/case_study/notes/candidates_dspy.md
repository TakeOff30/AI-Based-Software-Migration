# T1b — Candidate retrieval for dspy

Repository [stanfordnlp/dspy](https://github.com/stanfordnlp/dspy) at `a3874e343174ddfba755d38a6d5dc0fbbd168b4c` (2026-03-23), outgoing library `litellm` 1.82.6.

## Run

- Code: `candidate_retrieval.main` on branch `recon-pipeline` at `426dd47ba287d35cbdd52c4206278f95fd3b00e9`, CodeQL 2.27.0 on the host (`~/tools/codeql`).
- Command: `python -m candidate_retrieval.main pypi <checkout> litellm 1.82.6 --mode record --snapshot-id t1b-dspy --snapshot-dir data/candidate_retrieval/t1b3 --data-dir data/priors`.
- Model for API mapping: `deepseek/deepseek-v4-flash` through OpenRouter (default provider routing), 113 calls, 2026-10-17T08:31Z to 2026-10-17T09:33Z, errors: 1 (one answer wrapped in a Markdown code fence failed JSON parsing).
- Lookups (PyPI, Libraries.io, deps.dev, OSV, Scorecard) ran live on 2026-10-17, so versions are today's, not the base date's. Recorded store and log: `data/candidate_retrieval/t1b3/` in the main checkout (git-ignored). Result JSON: `candidates_dspy.json` next to this file.
- CodeQL rows for `litellm` over the whole repository (tests included): 1137. The subject's scope is narrower (`dspy`, 29 sites).
- Two earlier attempts in Docker were killed for memory while fetching the API surface of `transformers` 5.20.1 (a candidate); a third hung on OpenRouter with `:floor` routing. This run is the first complete one.

## Candidates that passed the gate (14, top 10 shown, ranked, lower security score is safer)

The run generated 92 candidates. The gate dropped 78 and kept 14. The run used the default `--top-k 10`, so it returned only the 10 best ranked. The 4 it cut were `litellm` 1.95.1, `litellm` 1.96.2, `langchain` 1.4.6 (API coverage 0.44) and `langchain-openai` 1.7.2 (API coverage 0.32).

| Rank | Candidate | Kind | Relation | API coverage | Security score | added_dependencies | Scorecard maintained / code_review / security_policy | What it is |
|---|---|---|---|---|---|---|---|---|
| 1 | `portkey-ai` 2.3.4 | substitution | COMPETITOR | 0.66 | 2.21 | 3 | 9.0 / 10.0 / 10.0 | Portkey gateway SDK: an OpenAI-compatible client that routes to many providers through Portkey. |
| 2 | `openai` 3.33.0 | substitution | COMPETITOR | 0.59 | 0.25 | 0 | 10.0 / 9.0 / 10.0 | The official OpenAI SDK, already a dependency of the project; it speaks the OpenAI HTTP API that the oracle tests check. |
| 3 | `freellmpool` 0.13.0 | substitution | COMPETITOR | 0.59 | 1.50 | 0 | 10.0 / 4.0 / 10.0 | A small pool of free LLM endpoints; 4.0 code-review score, little known. |
| 4 | `litellm` 1.88.6 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 5 | `litellm` 1.89.7 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 6 | `litellm` 1.90.7 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 7 | `litellm` 1.91.5 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 8 | `litellm` 1.92.2 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 9 | `litellm` 1.93.2 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |
| 10 | `litellm` 1.94.3 | version | VERSION_UPGRADE | 0.46 | 0.35 | 1 | 10.0 / 10.0 / 10.0 | Same library, newer release: removes the 1.82.6 proxy advisories but keeps the project on litellm. |

API mappings the LLM chose for the substitutes:

- `portkey-ai`: `Choices` -> `portkey_ai.PortkeyResponse.choices`; `ModelResponse` -> `portkey_ai.api_resources.types.response_type.Response`; `OpenAIChatCompletion` -> `portkey_ai.Completion`; `_logging.verbose_logger` -> `portkey_ai.langchain.LangchainCallbackHandler.portkey_logger`; `acompletion` -> `portkey_ai.AsyncBetaCompletions.parse`; `aembedding` -> `portkey_ai.api_resources.apis.AsyncEmbeddings.create`; `aresponses` -> `portkey_ai.openai.AsyncOpenAI.responses`; `cache` -> `portkey_ai.LLMOptions.cache`; `supports_response_schema` -> `portkey_ai.openai.types.shared.response_format_json_schema.JSONSchema`; `text_completion` -> `portkey_ai.AsyncCompletion.create`; `types.llms.openai.ResponseAPIUsage` -> `portkey_ai.openai.types.responses.response_usage`; `types.llms.openai.ResponsesAPIResponse` -> `portkey_ai.openai.types.responses.response`; `types.utils.Delta` -> `portkey_ai.api_resources.types.chat_complete_type.Delta`; `types.utils.StreamingChoices` -> `portkey_ai.api_resources.types.chat_complete_type.StreamChoice`; `types.utils.Usage` -> `portkey_ai.api_resources.utils.Usage`; `utils.ChatCompletionMessageToolCall` -> `portkey_ai.api_resources.types.chat_complete_type.ChatCompletionMessageToolCall`; `utils.Choices` -> `portkey_ai.api_resources.types.chat_complete_type.Choice`; `utils.ModelResponse` -> `portkey_ai.api_resources.types.response_type.Response`
- `openai`: `Choices` -> `openai.types.chat.ChatCompletion.choices`; `ModelResponse` -> `openai.types.responses.Response`; `ModelResponseStream` -> `openai.types.responses.ResponseStreamEvent`; `acompletion` -> `openai.resources.chat.AsyncCompletions.create`; `aembedding` -> `openai.resources.AsyncEmbeddings.create`; `text_completion` -> `openai.resources.AsyncCompletions.create`; `types.llms.openai.ResponseAPIUsage` -> `openai.types.responses.response_usage`; `types.llms.openai.ResponsesAPIResponse` -> `openai.types.responses.Response`; `types.utils.GenericStreamingChunk` -> `openai.lib.streaming.chat.ChunkEvent.chunk`; `types.utils.ModelResponseStream` -> `openai.resources.ModelsWithStreamingResponse`; `types.utils.StreamingChoices` -> `openai.types.chat.chat_completion.Choice`; `types.utils.Usage` -> `openai.types.decision.Usage`; `utils.ChatCompletionMessageToolCall` -> `openai.types.chat.ChatCompletionMessageToolCall`; `utils.Choices` -> `openai.types.Completion.choices`; `utils.Function` -> `openai.types.FunctionDefinition`; `utils.Message` -> `openai.types.conversations.Message`; `utils.ModelResponse` -> `openai.types.responses.Response`
- `freellmpool`: `ContextWindowExceededError` -> `freellmpool.ContextWindowExceeded`; `ModelResponseStream` -> `freellmpool.client.stream_call`; `OpenAIChatCompletion` -> `freellmpool.Reply`; `RateLimitError` -> `freellmpool.errors.ProviderHTTPError`; `_logging.verbose_logger` -> `freellmpool.observe.logger`; `acompletion` -> `freellmpool.aio.AsyncPool.achat`; `atext_completion` -> `freellmpool.aio.AsyncPool.achat`; `completion` -> `freellmpool.Pool.chat`; `embedding` -> `freellmpool.Pool.embed`; `supports_function_calling` -> `freellmpool.conformance.FEATURE_TOOLS`; `supports_response_schema` -> `freellmpool.conformance.FEATURE_JSON_SCHEMA`; `text_completion` -> `freellmpool.Pool.ask`; `types.llms.openai.ResponseAPIUsage` -> `freellmpool.artifacts.RunRecord.usage`; `types.llms.openai.ResponsesAPIResponse` -> `freellmpool.Reply.raw`; `types.utils.Delta` -> `freellmpool.stats.StatsStore.add`; `types.utils.GenericStreamingChunk` -> `freellmpool.client.stream_call`; `types.utils.ModelResponseStream` -> `freellmpool.client.stream_call`; `types.utils.Usage` -> `freellmpool.artifacts.RunRecord.usage`; `utils.Choices` -> `freellmpool.panel.PanelResult.__init__`; `utils.Function` -> `freellmpool.client.PostFn`; `utils.Message` -> `freellmpool.client.Message`; `utils.ModelResponse` -> `freellmpool.Model.name`

## Candidates the gate dropped (78)

72 were dropped only for API coverage below 0.20. The other 6 depend on `litellm` itself, and their coverage was also below 0.20.

- litellm-proxy-extras: API coverage 0.00 below 0.20
- litellm-enterprise: API coverage 0.00 below 0.20
- langchain-arcade: API coverage 0.00 below 0.20
- litellm-core: API coverage 0.00 below 0.20
- litellm-dev: API coverage 0.00 below 0.20
- vllm-sr-sim: API coverage 0.00 below 0.20
- litellm-haystack: depends on litellm itself; API coverage 0.00 below 0.20
- amp-instrumentation: API coverage 0.00 below 0.20
- langchain-core: API coverage 0.00 below 0.20
- langchain-anthropic: API coverage 0.00 below 0.20
- langchain-text-splitters: API coverage 0.00 below 0.20
- langchain-ollama: API coverage 0.00 below 0.20
- langchain-huggingface: API coverage 0.00 below 0.20
- strands-agents: API coverage 0.00 below 0.20
- claude-agent-sdk: API coverage 0.02 below 0.20
- lfx-azure: API coverage 0.00 below 0.20
- langextract-azureopenai: API coverage 0.00 below 0.20
- slidedeckai: depends on litellm itself; API coverage 0.00 below 0.20
- co-op-translator: API coverage 0.02 below 0.20
- strands-agents-tools: API coverage 0.00 below 0.20
- mypy-boto3-bedrock: API coverage 0.00 below 0.20
- endstone: API coverage 0.00 below 0.20
- types-aiobotocore-bedrock: API coverage 0.00 below 0.20
- hindsight-agentcore: API coverage 0.00 below 0.20
- strands-harness: API coverage 0.00 below 0.20
- pycognito: API coverage 0.00 below 0.20
- razorpay: API coverage 0.02 below 0.20
- serverless-wsgi: API coverage 0.00 below 0.20
- dcc-mcp-server: API coverage 0.00 below 0.20
- py3amf: API coverage 0.00 below 0.20
- langgraph: API coverage 0.02 below 0.20
- mlflow: API coverage 0.05 below 0.20
- langchain-litellm: depends on litellm itself; API coverage 0.00 below 0.20
- datafog: API coverage 0.02 below 0.20
- promptulate: depends on litellm itself; API coverage 0.00 below 0.20
- hindsight-litellm: depends on litellm itself; API coverage 0.05 below 0.20
- transformers: API coverage 0.05 below 0.20
- datasets: API coverage 0.02 below 0.20
- fastmcp: API coverage 0.05 below 0.20
- mcp: API coverage 0.05 below 0.20
- paritok: API coverage 0.02 below 0.20
- nadirclaw: depends on litellm itself; API coverage 0.02 below 0.20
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
- composio: API coverage 0.00 below 0.20
- dcc-mcp-core: API coverage 0.00 below 0.20
- zebbern-kali-mcp: API coverage 0.00 below 0.20
- arcade-ai: API coverage 0.00 below 0.20
- nya-proxy: API coverage 0.00 below 0.20
- openai-forward: API coverage 0.05 below 0.20
- ai-forward: API coverage 0.00 below 0.20
- ruff: API coverage 0.00 below 0.20
- polars: API coverage 0.00 below 0.20
- selenium: API coverage 0.02 below 0.20
- orjson: API coverage 0.00 below 0.20
- flatbuffers: API coverage 0.00 below 0.20
- qiskit: API coverage 0.00 below 0.20
- chromadb: API coverage 0.05 below 0.20
- watchfiles: API coverage 0.00 below 0.20
- pydantic-core: API coverage 0.00 below 0.20
- finclip-openskills: API coverage 0.00 below 0.20
- tuffcli: API coverage 0.00 below 0.20
- githubv3py: API coverage 0.00 below 0.20
- mathix: API coverage 0.00 below 0.20
- aluratemp-matheusnascimento: API coverage 0.00 below 0.20
- langchain-google-genai: API coverage 0.00 below 0.20
- langchain-google-community: API coverage 0.00 below 0.20
- langchain-google-vertexai: API coverage 0.00 below 0.20
- agentmake: API coverage 0.15 below 0.20
- genkit-vertexai: API coverage 0.00 below 0.20
