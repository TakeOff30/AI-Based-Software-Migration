# Benchmark patches

Local changes to the `timemachine-bench` submodule. They are kept here because the submodule tracks the upstream repository (pinned at `9928dbf`), which this project cannot push to. Both patches change the benchmark's single agent baseline, `agents/src/main/solve_openai.py`.

- `solve_openai-openrouter-provider.patch`: sends `OPENROUTER_PROVIDER` (a JSON object) as OpenRouter's `provider` routing, so a run can pin the quantization, for example `{"quantizations": ["fp8"]}`. When the variable is unset the baseline behaves as upstream.
- `solve_openai-gemini-native-client.patch`: applied on top of the first one. A model whose name starts with `gemini` is served by `ChatGoogleGenerativeAI` (key from `GEMINI_API_KEY`) instead of `ChatOpenAI`, because Gemini 3 rejects a conversation whose tool calls come back without their thought signature, and the OpenAI compatible endpoint drops it. When the history is truncated so that it starts with a function call, a placeholder user turn is put in front, since Gemini rejects that order too. Other models behave as before.

The Gemini patch needs `langchain-google-genai` 3.x or later, which requires `langchain-core` 1.x, while the benchmark environment pins `langchain-core` 0.3.76. Gemini runs therefore use a separate environment with the benchmark's pins except `langchain-core` 1.6.6, `langchain-openai` 1.0.3, `openai` 1.109.1, `langsmith` 0.14.1, `pydantic` 2.13.5, `pydantic-core` 2.46.5, `typing-extensions` 4.16.0 and `typing-inspection` 0.4.4, plus `langchain-google-genai` 4.4.0.

Apply the patches after `git submodule update --init`:

```bash
git -C benchmark/timemachine-bench apply ../patches/solve_openai-openrouter-provider.patch
git -C benchmark/timemachine-bench apply ../patches/solve_openai-gemini-native-client.patch   # Gemini runs only
```
