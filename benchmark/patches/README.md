# Benchmark patches

Local changes to the `timemachine-bench` submodule, kept here because the submodule tracks the
upstream repository (pinned at `9928dbf`), which this project cannot push to.

| Patch | Change |
|-------|--------|
| `solve_openai-openrouter-provider.patch` | The single-agent baseline (`agents/src/main/solve_openai.py`) sends `OPENROUTER_PROVIDER` (JSON) as OpenRouter's `provider` routing object, so a run can pin quantization, e.g. `{"quantizations": ["fp8"]}`. Unset, the baseline behaves as upstream. |
| `solve_openai-gemini-native-client.patch` | Applied on top of the OpenRouter patch. A model name starting with `gemini` is served by `langchain_google_genai.ChatGoogleGenerativeAI` (temperature 0, key from `GEMINI_API_KEY`) instead of `ChatOpenAI`: Gemini 3 rejects the second turn ("Function call is missing a thought_signature") unless each tool call's thought signature is sent back, and the OpenAI-compatible endpoint drops it. Its HTTP 400 (`GoogleInvalidRequestError`) is handled like OpenAI's `BadRequestError` (not retried, rolled back). When `truncate_history` (after the second test execution) leaves the history starting with the model's function-call turn, a user turn "Earlier conversation omitted." is put before it: Gemini rejects a function-call turn that follows neither a user nor a function-response turn, and every later call failed (5 client errors ended 2 of the first 11 Flash tasks). The placeholder adds no information, so Gemini sees what the other models saw after truncation. Other models behave as before. |

The Gemini patch needs `langchain-google-genai` 3.x or later, and every such version requires langchain-core 1.x, while the benchmark env pins langchain-core 0.3.76 (through `langchain-openai==0.3.33`). The Gemini runs therefore use their own env with the benchmark's pins except `langchain-core` 1.6.6, `langchain-openai` 1.0.3, `openai` 1.109.1, `langsmith` 0.14.1, `pydantic` 2.13.5 / `pydantic-core` 2.46.5, `typing-extensions` 4.16.0 and `typing-inspection` 0.4.4, plus `langchain-google-genai` 4.4.0 (`langgraph` 0.4.10 and its checkpoint/prebuilt/sdk packages are unchanged). `langchain-google-genai` 2.1.12, the last release for langchain-core 0.3, does not send the signature back.

Apply after `git submodule update --init`:

```bash
git -C benchmark/timemachine-bench apply ../patches/solve_openai-openrouter-provider.patch
git -C benchmark/timemachine-bench apply ../patches/solve_openai-gemini-native-client.patch   # Gemini runs only
```
