# Subject: dspy (litellm -> any-llm-sdk 1.12.1)

dspy at `a3874e343` (2026-03-23), the parent of the commit that pinned `litellm<=1.82.6` after litellm's
PyPI releases 1.82.7 and 1.82.8 were trojanised. The run migrates the `dspy` package from litellm to
any-llm-sdk 1.12.1 (import root `any_llm`). Background and the choice of target:
`notes/repo_search_supply_chain.md` on `cs/T1b`, §6 and §7.1.

## Files

- `../dspy.toml`: the subject. `protected_test_paths = ["tests/oracle"]`: the oracle's old place in the
  tree, which no agent may write.
- `Dockerfile`: the test image. Dependencies come from the frozen PyPI proxy at 2026-03-23. The suite runs
  with `--continue-on-collection-errors`, so a test file that still imports litellm fails alone instead of
  stopping every other test.
- `setup.patch`: the developer's dependency change: litellm replaced by any-llm-sdk, also in the dev extra.
- `oracle/`: 21 HTTP-level tests that run every litellm call site against a local OpenAI-compatible
  server (`fake_provider.py`) and assert only on what reaches the wire, so they hold for any client.
  They are not in the agent's tree: the harness bakes them into the image at `/opt/case_study/oracle`
  and runs them as their own pytest process (harness README §4). `node_ids.txt` lists the 21 node ids
  the run must collect. `conftest.py` also resets dspy's settings after each test, which dspy's own
  `tests/conftest.py` did while the oracle lived in `tests/oracle`.
- `sbom_source.json`, `sbom_target.json`: the runtime dependencies before and after the change.

## Deselected tests (Dockerfile `deselect.txt`)

47 tests fail on the untouched tree in this image (base commit, litellm 1.82.6 installed), so they are
deselected in every run, before and after the migration.

- **34: litellm version drift.** The tests build litellm `ModelResponse` objects by hand, and the
  installed litellm 1.82.6 no longer matches what they build: the deselected tests in
  `tests/adapters/` (25), `tests/clients/test_lm.py` except `test_lm_history_size_limit` (4),
  `tests/predict/test_chain_of_thought.py` (2), `tests/teleprompt/test_bootstrap_trace.py` (1) and
  `tests/utils/test_settings.py` (2).
- **9: downloads.** `tests/signatures/test_adapter_image.py`: they fetch images and PDFs from the
  internet, which the offline test container blocks.
- **4: timing or history assertions.** `tests/clients/test_lm.py::test_lm_history_size_limit` and the
  three `tests/primitives/test_base_module.py::test_module_history*` tests.

The counts are the ones recorded when the subject was set up (`notes/repo_search_supply_chain.md` §6);
the split of `tests/clients/test_lm.py` follows the test names.

## What the oracle checks

Every test sets up dspy the way a user would, points it at the local server, and asserts on two
things only: what dspy returns, and the HTTP requests the server received. No test imports litellm or
the target library, so a correct migration to any client passes.

- **Calls:** sync and async chat, text-completion, responses and embedding calls each send one request
  to the right endpoint, with the model name and input, and dspy parses the reply.
- **Retries:** with `num_retries=1`, a request answered with HTTP 429 is sent again, unchanged, and
  the second reply is used.
- **Usage:** with `track_usage=True`, `get_lm_usage()` reports the `prompt_tokens`,
  `completion_tokens` and `total_tokens` the server returned.
- **Structured output:** JSONAdapter asks for a JSON schema, and falls back to JSON mode for outputs
  that have no strict schema.
- **Tools:** native function calling sends the tools and parses the tool call.
- **Reasoning:** a reasoning model gets `reasoning_effort` instead of a reasoning field in the prompt,
  and a non-reasoning model keeps the field.
- **Streaming:** the stream listener yields the answer field and the final prediction, and
  `streaming_response` writes the raw chunks as server-sent events.
- **Errors:** a context-window error makes ReAct truncate its trajectory, and makes ChatAdapter stop
  instead of retrying in JSON mode. An unparseable reply makes ChatAdapter retry in JSON mode.
- **Logging:** `enable_litellm_logging` and `disable_litellm_logging` can be called.

Left out on purpose, because no assertion on them would hold for every correct client:

- The log level the logging switches set. The target library's logger name and what it logs are its
  own.
- Models without function calling or structured output. litellm decides this from its own per-model
  table. A client without that table must decide it some other way, so which model counts as "not
  capable" depends on the migration.
- Providers other than OpenAI-compatible ones. Each would need its own fake server and wire format.
- The cost in `history` (`_hidden_params["response_cost"]`). litellm computes it from its own price
  table; the server does not send it.

### How the oracle was checked

On 2026-10-17 the oracle ran with dspy at the base commit and litellm 1.82.6 installed, with the
guard plugin off (it rejects litellm by design). All 21 tests passed in three runs, and `pytest
--collect-only` gave exactly the ids in `node_ids.txt`. The two newest tests were also run against two
broken copies of dspy, and each failed on the copy it targets:

- `num_retries` forced to 0 in `dspy/clients/lm.py`: the retry test fails.
- The usage tracker given `{"prompt_tokens": 0}` instead of the response's usage: the usage test fails.
