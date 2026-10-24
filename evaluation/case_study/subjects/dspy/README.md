# Subject: dspy (litellm to any-llm-sdk 1.12.1)

dspy at `a3874e343`, the parent of the commit that pinned `litellm<=1.82.6` after litellm's PyPI
releases 1.82.7 and 1.82.8 were trojanised (GHSA-5mg7-485q-xm76). The run migrates the `dspy` package
from litellm to any-llm-sdk 1.12.1 (import root `any_llm`), the newest release in the base-date snapshot.

## Files

- `../dspy.toml`: the subject. `test_edit_policy = "harness_only"`, since dspy's own test files import or
  patch litellm. `protected_test_paths = ["tests/oracle"]` keeps any agent from writing there.
- `Dockerfile`: the test image. Dependencies come from the frozen PyPI proxy at the base-commit date and
  the tests run offline. The suite runs with `--continue-on-collection-errors`, so a test file that still
  imports litellm fails alone instead of stopping every other test.
- `setup.patch`: the developer's dependency change: litellm replaced by `any-llm-sdk>=1.12.1` in the
  runtime dependencies and removed from the dev extra.
- `oracle/`: 21 HTTP-level tests, `fake_provider.py` (a local OpenAI-compatible server), `conftest.py`
  (the guard, the provider fixture and a reset of dspy's settings after each test) and `node_ids.txt`
  (the 21 node ids a run must collect). The harness bakes them into the image at `/opt/case_study/oracle`
  and runs them as their own pytest process (harness README §4).
- `sbom_source.json`, `sbom_target.json`: runtime dependencies before and after the change. Git-ignored;
  the runner writes them with the subject's `sbom_command` when they are missing.

## Deselected tests

47 tests fail on the untouched tree in this image (base commit, litellm 1.82.6 installed). They are
listed in the Dockerfile's `deselect.txt` and dropped in every run, before and after the migration, by a
small pytest plugin (`--deselect` matches node id prefixes, so `test_x` would also drop `test_x_async`).

- **34: litellm version drift.** These tests build litellm response objects by hand, and the installed
  litellm 1.82.6 no longer matches what they build: `tests/adapters/` (25), `tests/clients/test_lm.py`
  except `test_lm_history_size_limit` (4), `tests/predict/test_chain_of_thought.py` (2),
  `tests/teleprompt/test_bootstrap_trace.py` (1) and `tests/utils/test_settings.py` (2).
- **9: downloads.** `tests/signatures/test_adapter_image.py` fetches images and PDFs from the internet,
  which the offline test container blocks.
- **4: timing or history assertions.** `tests/clients/test_lm.py::test_lm_history_size_limit` and the
  three `tests/primitives/test_base_module.py::test_module_history*` tests.

## What the oracle checks

Every test sets up dspy the way a user would, points it at the local server, and asserts on two things
only: what dspy returns, and the HTTP requests the server received. No test imports litellm or the target
library, so a correct migration to any client passes.

- **Calls:** sync and async chat, text completion, responses and embedding calls each send one request to
  the right endpoint, with the model name and input, and dspy parses the reply.
- **Retries:** with `num_retries=1`, a request answered with HTTP 429 is sent again and the second reply
  is used.
- **Usage:** with `track_usage=True`, `get_lm_usage()` reports the token counts the server returned.
- **Structured output:** JSONAdapter asks for a JSON schema, and falls back to JSON mode for outputs that
  have no strict schema.
- **Tools:** native function calling sends the tools and parses the tool call.
- **Reasoning:** a reasoning model gets `reasoning_effort` instead of a reasoning field in the prompt; a
  model without reasoning keeps the field.
- **Streaming:** the stream listener yields the answer field and the final prediction, and
  `streaming_response` writes the raw chunks as server-sent events.
- **Errors:** a context window error makes ReAct truncate its trajectory and makes ChatAdapter stop
  instead of retrying in JSON mode. An unparseable reply makes ChatAdapter retry in JSON mode.
- **Logging:** `enable_litellm_logging` and `disable_litellm_logging` can be called.

Left out on purpose, because no assertion on them would hold for every correct client: the log level
the logging switches set, models without function calling or structured output (litellm decides this from
its own model table), providers other than OpenAI-compatible ones, and the cost in `history`, which
litellm computes from its own price table.
