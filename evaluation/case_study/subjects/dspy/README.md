# Subject: dspy (litellm -> any-llm-sdk 1.12.1)

dspy at `a3874e343` (2026-03-23), the parent of the commit that pinned `litellm<=1.82.6` after litellm's
PyPI releases 1.82.7 and 1.82.8 were trojanised. The run migrates the `dspy` package from litellm to
any-llm-sdk 1.12.1 (import root `any_llm`). Background and the choice of target:
`notes/repo_search_supply_chain.md` on `cs/T1b`, §6 and §7.1.

## Files

- `../dspy.toml`: the subject. `protected_test_paths = ["tests/oracle"]`: the oracle's old place in the
  tree, which no agent may write.
- `Dockerfile`: the test image. Dependencies come from the frozen PyPI proxy at 2026-03-23.
- `setup.patch`: the developer's dependency change: litellm replaced by any-llm-sdk, also in the dev extra.
- `oracle/`: 19 HTTP-level tests that run every litellm call site against a local OpenAI-compatible
  server (`fake_provider.py`) and assert only on what reaches the wire, so they hold for any client.
  They are not in the agent's tree: the harness bakes them into the image at `/opt/case_study/oracle`
  and runs them as their own pytest process (harness README §4). `node_ids.txt` lists the 19 node ids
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
