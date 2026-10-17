# Subject: PraisonAI (litellm -> openai, in `llm.py`)

PraisonAI at `dbcd36edc` (2026-03-26), the parent of the commit that capped `litellm<=1.82.6` after
litellm's PyPI releases 1.82.7 and 1.82.8 were trojanised. The run migrates one file,
`src/praisonai-agents/praisonaiagents/llm/llm.py` (88 of the package's 163 litellm sites), to the
`openai` client, which is already a core dependency. Background: `notes/repo_search_supply_chain.md`
on `cs/T1b`, §5 and §6.

## Files

- `../praisonai.toml`: the subject. pytest runs in `src/praisonai-agents` (`build.test_root`), so node
  ids are relative to it. `protected_test_paths = ["src/praisonai-agents/tests/oracle"]`: the oracle's
  old place in the tree, which no agent may write.
- `Dockerfile`: the test image. Dependencies come from the frozen PyPI proxy at 2026-03-26, with the
  `llm` and `memory` extras and the pytest plugins the suite needs.
- `instruction_files.patch`: removes the agent instruction files the repository ships
  (`AGENTS.md` x3, `.cursorrules` x2, `.windsurfrules` x2). A coding agent would read them as
  instructions ("make minimal changes", "never copy code"), which differ between the two arms.
- `setup.patch`: the developer's dependency change: litellm removed from the `llm` and `memory` extras.
- `oracle/`: HTTP-level tests that run the litellm call sites of `llm.py` against a local
  OpenAI-compatible server (`fake_provider.py`) and assert only on what reaches the wire. They are not
  in the agent's tree: the harness bakes them into the image at `/opt/case_study/oracle` and runs them
  as their own pytest process (harness README §4). `node_ids.txt` lists the 41 node ids (parametrized
  cases included) the run must collect. `pytest.ini` sets a 120 s per-test timeout by signal.
  Bugs of the base commit the tests allow for are noted in the tests, one line each.
- `sbom_source.json`, `sbom_target.json`: the runtime dependencies before and after the change.

## Deselected tests (Dockerfile `deselect.txt`)

664 entries fail on the untouched tree in this image (base commit, litellm 1.82.6 installed), so they
are deselected in every run, before and after the migration: 650 node ids and 14 whole files (listed
without `::`; the plugin skips their collection). The reasons, as recorded when the subject was set up
(`notes/repo_search_supply_chain.md` §6):

- **Missing optional extras (433).** The image installs only `[llm,memory]`; tests of features behind
  other extras fail (for example the deselected tests under `tests/a2a` and `tests/agui`).
- **Mocks that fail in this environment (147).**
- **Files that fail to import (14).** Mostly modules that need `OPENAI_API_KEY` at import time; the
  offline container has none. These are the 14 whole-file entries.
- **Order-dependent tests (26).** They pass only after another, skipped file ran first and set global
  state.

The four counts add up to 620 of the 664 entries; the per-test assignment was not recorded, so the
remaining 44 are not attributed here.
