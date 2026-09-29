# Benchmark patches

Local changes to the `timemachine-bench` submodule, kept here because the submodule tracks the
upstream repository (pinned at `9928dbf`), which this project cannot push to.

| Patch | Change |
|-------|--------|
| `solve_openai-openrouter-provider.patch` | The single-agent baseline (`agents/src/main/solve_openai.py`) sends `OPENROUTER_PROVIDER` (JSON) as OpenRouter's `provider` routing object, so a run can pin quantization, e.g. `{"quantizations": ["fp8"]}`. Unset, the baseline behaves as upstream. |

Apply after `git submodule update --init`:

```bash
git -C benchmark/timemachine-bench apply ../patches/solve_openai-openrouter-provider.patch
```
