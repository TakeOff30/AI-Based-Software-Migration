# T1b — Repository search for a supply-chain trigger

Search date 2026-10-16. Task: pairs of repositories (smaller, bigger) that depend on a PyPI or Maven
library whose real releases were hit by a supply-chain attack. The repository's own code does not
have to reach the malicious code: installing the library was enough to be at risk.

## 1. Incidents

Sources: the GitHub advisory database (`gh api '/advisories?type=malware&ecosystem=pip|maven'
--paginate`: 11,793 PyPI and 2 Maven entries; reviewed advisories since 2025-01-01: 3,114 PyPI,
plus Maven, grepped for compromise/malicious/backdoor/hijack/stealer), and OSV's `MAL-*` entries
(`PyPI/all.zip`: 11,838, `Maven/all.zip`: 2). Almost all entries are typosquats. A package was kept
only if it appears in the top 15,000 PyPI packages by downloads
(`hugovk.github.io/top-pypi-packages`, snapshot 2026-10-01) and the advisory names specific releases
of the real project. Dependents are from Libraries.io (`dependents_count`) and deps.dev (dependents
of the latest version only, so lower).

| TPL | Affected releases | Date (UTC) | Payload | Deleted from PyPI? | Dependents (Libraries.io) | Kept? |
|---|---|---|---|---|---|---|
| `litellm` | 1.82.7, 1.82.8 | 2026-03-24 | Credential harvester; 1.82.8 adds `litellm_init.pth`, so it runs on every Python start. Token stolen through the compromised Trivy action (TeamPCP). | yes (1.82.7–1.82.9 absent) | 4,187 | **yes** |
| `pytorch-lightning`, `lightning` | 2.6.2, 2.6.3 | 2026-04-30 | Runs at import; downloads a JavaScript runtime and runs an infostealer (credentials, cloud metadata, `gh`/`gcloud` tokens, shell history), then tries to spread with the stolen tokens ("mini Shai-Hulud"). | yes | 1,356 + 939 | **yes** (current pair) |
| `mistralai` | 2.4.6 | 2026-05-11/12 | Dropper added to `mistralai/client/__init__.py`; on Linux it downloads `transformers.pyz` and runs it in the background. Upload bypassed the project's Trusted Publishing. | yes | 773 | no: largest user has 18 lines in one file, no "bigger" repo |
| `num2words` | 0.5.15, 0.5.16 | 2025-07-28 | Maintainer phished; two releases with malware. | yes | 218 (deps.dev 798) | no: largest user has 13 lines, no "bigger" repo |
| `telnyx` | 4.87.1, 4.87.2 | 2026-03-27 | Stolen PyPI token (TeamPCP, three days after litellm); credential stealer; 4.87.1 broken by a typo. | yes | 5 | no: too few dependents |
| `guardrails-ai` | 0.10.1 | 2026-05-11 | Mini Shai-Hulud worm: steals credentials and republishes packages it can reach. | yes | 108 | no: too few dependents |
| `durabletask` | 1.4.1–1.4.3 | 2026-05-19 | Maintainer account takeover; import-time dropper fetching a credential-theft framework (cloud IMDS, Kubernetes, Vault). | yes | 6 | no: too few dependents |
| `elementary-data` | 0.23.3 | 2026-04-24 | CI script injection, forged release; payload in a `.pth` file. | yes | 3 | no: a CLI, not imported |
| `pantheon-agents` | 0.6.1, 0.6.2 | 2026-08 | Trojanised releases with a credential stealer. | yes | 2 | no: too few dependents |
| `fastapi` 0.136.3, `strawberry-graphql` 0.315.6, `massive` 2.8.0 | — | 2026-05 | OSV entries from one scanner | — | — | no: all three **withdrawn** on 2026-05-26 (false positives) |

Maven: the two malware entries are `org.mvnpm:posthog-node` 4.18.1 (an npm package repackaged as a
webjar, from the npm Shai-Hulud wave) and `io.github.leetcrunch:scribejava-core` 8.3.5 (a lookalike
group id, not the real ScribeJava). No reviewed Maven advisory describes a compromised release.
Maven has no usable incident.

Links opened (advisories and their references, read through `gh api /advisories/<id>` and the OSV
dump):
- litellm: [GHSA-5mg7-485q-xm76](https://github.com/advisories/GHSA-5mg7-485q-xm76),
  [GHSA-92x9-889m-jgmw](https://github.com/advisories/GHSA-92x9-889m-jgmw) (malware mirror), OSV MAL-2026-2144.
- Lightning: [GHSA-w37p-236h-pfx3](https://github.com/advisories/GHSA-w37p-236h-pfx3),
  [GHSA-g4wr-mm54-799x](https://github.com/advisories/GHSA-g4wr-mm54-799x), OSV MAL-2026-3201.
- mistralai: [GHSA-wx9m-wx4f-4cmg](https://github.com/advisories/GHSA-wx9m-wx4f-4cmg), OSV MAL-2026-3608.
- num2words: [GHSA-jxr6-qrxx-2ph2](https://github.com/advisories/GHSA-jxr6-qrxx-2ph2), OSV MAL-2025-6794.
- telnyx: [GHSA-955r-262c-33jc](https://github.com/advisories/GHSA-955r-262c-33jc), OSV MAL-2026-2254.
- guardrails-ai: [GHSA-xmpw-2vmm-p4p6](https://github.com/advisories/GHSA-xmpw-2vmm-p4p6), OSV MAL-2026-3607.
- durabletask, elementary-data, fastapi, strawberry-graphql, massive: OSV MAL-2026-4174, -3083,
  -4750, -4771, -4795 (read from the OSV dump; not opened as web pages).
- Deletion checked with `https://pypi.org/pypi/<pkg>/json` for every package above.

## 2. Candidates

**How they were found.** Sourcegraph stream search (`lang:python /^\s*(from|import)\s+<tpl>\b/
fork:no archived:no`), counting only production files (no tests, examples, docs). Repos with 1k+
stars, a permissive licence (MIT, Apache-2.0, BSD), Python, created before the attack and not in
TimeMachine-bench (1,145 `repo_name`s) were kept: 116 litellm, 68 mistralai, 28 num2words, 69 Lightning
repos (Lightning also required a push in 2026). Each was cloned at its last commit before the attack
and grepped for import files and lines. GitHub commit search (`remove litellm`, `pin litellm`,
`litellm supply chain`, `litellm 1.82.6`, the same for mistralai and num2words) added repos that
reacted. mistralai and num2words were dropped here: no user has more than 18 lines in one file.

**Base commit** = the parent of the first reaction commit (pin, exclusion or removal). With no
reaction, the last commit before the attack. Dependencies were installed with
`uv pip install --exclude-newer <base-commit time>`, so the TPL version is what a developer got that
day. The malicious releases are deleted, so that install can never get them back; "pin allowed the
bad release" says whether the manifest would have accepted them on the attack day.

**Size** is the harness count (`run --measure-only` in the case-study image, Linux aarch64, CodeQL
2.27.0), from `supply_chain/<id>.draft.toml`. **Coverage** is from `supply_chain/coverage/run_cov.sh`:
install with network, then the repo's own tests in a container with `--network none`, one run with
`--cov --cov-context=test --json-report`, scored by `score_ctx.py`. "TPL-free" = passing tests whose
file neither imports the TPL nor names it in a patch target or `sys.modules` key; "any" = all passing
tests. Under the harness-only test-edit rule a TPL-using test can survive if the migration rewrites
its setup, so "any" is the upper bound and "TPL-free" the lower bound.

| Repo | Stars | Licence | Last push | TPL at base (pin allowed bad release?) | Maintainer reaction (commit) | \|R\| (files) | TPL-free / any | Tests | Offline | Builds at base date |
|---|---|---|---|---|---|---|---|---|---|---|
| **litellm** (attack 2026-03-24) | | | | | | | | | | |
| [stanfordnlp/dspy](https://github.com/stanfordnlp/dspy) | 38,661 | MIT | 2026-10-16 | 1.82.6 (`>=1.64.0`: yes) | pin `<=1.82.6` (`66e33399`, 03-24), then refactors that take litellm out of adapters (`d0b89320`, 03-27) | 29 (11) | **10% / 62%**; 31% after the scoring fixes in §4; **100%** with our HTTP-level tests (§4) | pytest, 708 passed (734 with ours) | yes | yes (needs libsndfile) |
| [SWE-agent/mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) | 8,577 | MIT | 2026-10-12 | 1.82.6 (`>=1.75.5`: yes) | exclude 1.82.7/1.82.8 (`491b2ed`, 03-24) | 23 (5) | **0% / 48%** | pytest, 469 passed | yes | yes |
| [SWE-agent/SWE-agent](https://github.com/SWE-agent/SWE-agent) | 20,578 | MIT | 2026-10-12 | 1.82.6 (unpinned: yes) | exclude (`0f4f3bba`, 03-24) | 27 (1) | **0% / 63%** | pytest, 87 passed (31 need Docker) | partly | yes |
| [microsoft/graphrag](https://github.com/microsoft/graphrag) | 36,360 | MIT | 2026-10-12 | 1.82.3 (`~=1.80`: yes) | pin (`f0fd676`, 03-24) | 21 (6) | **0% / 0%** (unit tests never reach the wrapper) | pytest, 290 passed | yes | yes |
| [HKUDS/nanobot](https://github.com/HKUDS/nanobot) | 49,093 | MIT | 2026-10-16 | 1.82.6 (base is the pin commit itself: no) | pin, then full migration to openai + anthropic (`3dfdab704e`) | 26 (3) | not run (6 test files import litellm) | pytest | yes | yes (v1 subject) |
| [aristoteleo/PantheonOS](https://github.com/aristoteleo/PantheonOS) | 489 | BSD-2 | 2026-10-16 | `>=1.81.3`: yes | **full migration** to native SDK adapters (`04b7c0ac`, 03-30; merged `eaa4053b`, 04-03) | 47 (7) | not run | pytest | ? | ? |
| [openai/openai-agents-python](https://github.com/openai/openai-agents-python) | 30,090 | MIT | 2026-10-15 | `>=1.81.0,<2`: yes | pin `<=1.82.6` (`abd5cef0`, 03-25) | 49 (2) | not measured: `evdev` sdist failed to build (fixed in the image later, not rerun) | pytest | ? | no (first try) |
| [unclecode/crawl4ai](https://github.com/unclecode/crawl4ai) | 85,664 | Apache-2.0 | 2026-10-15 | `>=1.53.1`: yes | switch to its own fork `unclecode-litellm` (`01c685c`, 03-24) | 58 (7) | not run | pytest (browser, network) | unlikely | ? |
| [google/adk-python](https://github.com/google/adk-python) | 21,883 | Apache-2.0 | 2026-10-16 | `>=1.75.5`: yes | pin 1.82.6 (`77f1c41b`, 03-24) | 69 (1) | not run | pytest | ? | ? |
| [aden-hive/hive](https://github.com/aden-hive/hive) | 11,106 | Apache-2.0 | 2026-10-14 | `>=1.81.0`: yes | pin 1.81.7 (`3b4d6e46`, 03-24) | 76 (2) | not run | pytest | ? | ? |
| [comet-ml/opik](https://github.com/comet-ml/opik) | 22,658 | Apache-2.0 | 2026-10-16 | `>=1.79.2`: yes | lazy-import quarantine (`9f3d98d211`, 03-24), exclude bad versions (`19ae79d6e3`, 04-21) | 63 (10) | not run | pytest | ? | ? |
| [headroomlabs-ai/headroom](https://github.com/headroomlabs-ai/headroom) | 75,511 | Apache-2.0 | 2026-10-16 | `>=1.0.0`: yes | pin 1.82.3 (`cb215896`, 03-24) | 97 (16) | not run | pytest | ? | ? |
| [mlflow/mlflow](https://github.com/mlflow/mlflow) | 28,417 | Apache-2.0 | 2026-10-16 | `<2` in an extra: yes | pin (`9a97551c9`, 03-24), then **removal** from the `genai` extra, own cost table, own message types (`3ee20c42e`, `d77175445`, `64e747821`, 03-26/27) | 131 (21) | not run (21 test files use litellm) | pytest | ? | ? |
| [MervinPraison/PraisonAI](https://github.com/MervinPraison/PraisonAI) | 9,243 | MIT | 2026-10-16 | 1.82.6 (`>=1.81.0`: yes) | cap `<=1.82.6` (`1b8d7a02d`, 03-26) | 719 (51) | **6% / 6%**; 16% of the 251 sites in `praisonaiagents` (the `praisonai` package was not installed) | pytest, 5,138 passed | yes | yes (agents package) |
| **Lightning** (attack 2026-04-30) | | | | | | | | | | |
| [asteroid-team/asteroid](https://github.com/asteroid-team/asteroid) | 2,596 | MIT | 2026-09-29 | pytorch-lightning 2.5.5 (`lightning>=2.0.0`: yes on the attack day) | none; last commit before the attack is 2025-10-06 | 36 (6) | **8% / 83%** | pytest, 904 passed, 4 min | yes | yes |
| [autorope/donkeycar](https://github.com/autorope/donkeycar) | 3,526 | MIT | 2026-10-13 | 2.6.1 (unpinned: yes) | none | 38 (6) | **8% / 8%** (torch tests skip; `test_train.py` needs TensorFlow) | pytest, 119 passed | yes | yes (Python 3.11) |
| [sdatkinson/neural-amp-modeler](https://github.com/sdatkinson/neural-amp-modeler) | 3,094 | MIT | 2026-08-23 | 2.6.1 (unpinned: yes) | exclude: `pytorch_lightning<=2.6.1` plus a conftest guard (`e296039`, 04-30) | 101 (4) | **15% / 17%**; 15 training tests skip without the "standardized reamping" `.wav` files (downloaded separately, not in git) | pytest, 316 passed | yes | yes (needs Tk) |
| [stochasticai/xTuring](https://github.com/stochasticai/xTuring) | 2,674 | Apache-2.0 | 2026-10-14 | unpinned: yes | none | 68 (3) | not run | pytest | ? | ? |
| [pyannote/pyannote-audio](https://github.com/pyannote/pyannote-audio) | 10,658 | MIT | 2026-10-16 | uv.lock 2.6.1 (`>=2.4`: yes) | none | 112 (8) | not measured: `torchcodec` has no Linux aarch64 wheel; needs an x86_64 host | pytest | ? | not on aarch64 |
| [facebookresearch/pytorchvideo](https://github.com/facebookresearch/pytorchvideo) (trainer) | 3,570 | Apache-2.0 | 2026-10-16 | unpinned: yes | none | 306 (10) | 0%: tests need `hydra` and `torchrecipes`, which its setup does not install | pytest | — | no |
| [pyg-team/pytorch_geometric](https://github.com/pyg-team/pytorch_geometric) | 24,124 | MIT | 2026-10-06 | unpinned optional extra: yes | none | 404 (89), **inflated**: CodeQL follows values out of `data/lightning/datamodule.py` into tensor code (`utils/_scatter.py`, `sampler/*`), the real Lightning code is 2 files | not run | pytest | — | — |
| chemprop (current pair) | ~2,500 | MIT | — | 2.6.1 | none | 403 (19) | 73% / 76% | pytest | yes | yes |
| anomalib (current pair) | 6,241 | Apache-2.0 | — | 2.6.1 | exclude 2.6.2/2.6.3 | 1116 (102) | 76% (T3 run) | pytest | yes (weights cached) | yes |

Not run means |R| was measured but the test suite was not; those rows are kept because a later session
may want them. Draft TOMLs, `*.R_pre.csv` and `*.measured.json` for every row are in
`notes/supply_chain/`; scores and uncovered sites in `notes/supply_chain/coverage/<id>_score.txt` and
`<id>_uncovered.csv`.

**What the coverage numbers show.** For litellm, every measured repo reaches its litellm call sites
only from tests that patch litellm (`patch("…litellm.completion")`) or not at all. That is the nature
of an LLM-client library: the real call goes to the network, so tests mock it at the library
boundary. A migration removes that boundary, so those tests cannot judge it unchanged. The best
TPL-free share is 16% (PraisonAI's agents package). Lightning repos run training on CPU offline, so
their tests do execute the call sites; but in asteroid and donkeycar those tests build `pl.Trainer`
themselves. chemprop and anomalib are the only candidates whose call sites are mostly run by tests
that never touch the TPL.

## 3. Recommended pairs

**Pair 1 (recommended): keep chemprop (403) + anomalib (1116), Lightning.** No new candidate comes
close on the oracle: 73% and 76% of their call sites are run by passing, Lightning-free tests, against
at most 16% for any other repo here. The supply-chain trigger is the 2026-04-30 compromise of
`pytorch-lightning` 2.6.2/2.6.3, which anomalib reacted to with an exclusion pin. Weaknesses stay as
before: the size ratio is 2.8x (below 4x), and chemprop is far above the 15–40 band.

**Pair 2: asteroid (36, 6 files) + chemprop (403, 19 files), Lightning.** This one meets the size
rule: asteroid is in the 15–40 band and chemprop is 11x bigger. asteroid is MIT, 2.6k stars, and its
suite of 904 passing tests runs offline in 4 minutes. Base `76b485fd1230a54737a4104acaa74f7515fde48d`
(2025-10-06). Its weak points: only 8% of its sites are run by Lightning-free tests (83% by any
passing test: `tests/engine/system_test.py` and `scheduler_test.py` build a `pl.Trainer` themselves),
so the migration must also rewrite those two test files under the harness-only rule; and its base
date resolves `pytorch-lightning` 2.5.5, so it was never actually exposed (no commit near the attack,
no reaction).

**Pair 3: dspy (29, 11 files) + PraisonAI (719, 51 files), litellm.** The best-known litellm pair
with a real human reaction on both sides. dspy pinned `<=1.82.6` on the attack day and spent the
next three days moving litellm out of its adapters. PraisonAI capped litellm two days later. Bases:
dspy `a3874e343174ddfba755d38a6d5dc0fbbd168b4c` (2026-03-23), PraisonAI
`dbcd36edce120a3f66d11c006561ef537a1b1ac7` (2026-03-26). Both pins accepted 1.82.7/1.82.8 on the
attack day. Ratio 25x. The oracle was weak: dspy 10% TPL-free (62% any; 100% with the tests in §4), PraisonAI 6% (16% in its
agents package). Most of PraisonAI's call sites (`capabilities/*`, `llm/LLM.py`) are thin pass-throughs
to litellm functions that no offline test calls. A "tests pass" result here would mostly say that
nothing imports litellm any more, not that the behaviour is kept.

Compared with the current pair: pair 2 fixes the size rule but has a weaker oracle and a weaker
exposure story; pair 3 has the strongest supply-chain story (litellm, a famous incident, both repos
reacted) but the weakest oracle. If the oracle decides, pair 1 stays.

## 4. dspy with an HTTP-level oracle (added 2026-10-17)

**Why.** dspy's own tests reach its litellm call sites only by patching litellm, so they cannot
judge a migration (§2). We wrote tests one layer lower: they talk to a fake provider over HTTP, so
they pass for any client library that speaks the OpenAI HTTP API, before and after the migration.

**What was added** (`supply_chain/dspy/oracle_tests.patch`, applied with `git apply -p0` like any
`setup_patches` entry; checked against a fresh checkout of `a3874e34`):

- `tests/oracle/fake_provider.py`: a stdlib `ThreadingHTTPServer` on 127.0.0.1 that answers
  `/v1/chat/completions` (JSON and server-sent events), `/v1/completions`, `/v1/responses` and
  `/v1/embeddings` from queued replies, records every request, and can return the OpenAI 400
  `context_length_exceeded` error.
- `tests/oracle/test_http_oracle.py`: 19 tests. Each configures `dspy.LM("openai/...",
  api_base=<fake>, cache=False, num_retries=0)` and asserts only on the reply the caller gets and the
  request the provider receives:

```
chat, text, responses (sync + async)   -> one request to the right endpoint, answer parsed
Embedder (sync + async)                 -> one row per input, inputs sent as given
JSONAdapter                             -> json_schema for gpt-4o-mini; json_object for dict outputs
native tool calling                     -> tools sent; tool call parsed back
Reasoning field                         -> o3-mini gets reasoning_effort=low; gpt-4o-mini keeps the field
streaming                               -> StreamListener yields "Paris"; streaming_response emits chunks + [DONE]
ReAct + context-window error            -> retried with the oldest observation removed
ChatAdapter + context-window error      -> no JSON-mode retry;  unparseable reply -> JSON-mode retry
enable/disable litellm logging          -> callable, LM still works
```

None of the test files imports litellm or names it in a patch target, so all 19 count as TPL-free.
Two assertions encode model facts a replacement must also know (gpt-4o-mini supports structured
outputs, o3-mini supports reasoning effort); dspy upstream kept both checks when it moved them out of
litellm (`d0b89320`).

**Result** (offline, `--network none`, dependencies at 2026-03-23, litellm 1.82.6):

| Tests counted | Sites run (of 29) |
|---|---|
| dspy's own litellm-free tests | 9 (31%) |
| our 19 tests alone | **29 (100%)** |
| all passing litellm-free tests | 29 (100%) |

All 19 pass in 11 s. The full suite takes 90 s: 734 passed, 42 failed, 5 errors. The run without our
tests (before the `NO_PROXY` change below) had 708 passed, 41 failed, 13 errors; the failures were not
compared one by one. `run_cov.sh` now also exempts 127.0.0.1 from the dead proxy, so local servers
(ours and dspy's own litellm test server) are reachable while the network stays off.

**Break-the-site check** (`supply_chain/coverage/mutate_sites.py`, results in `dspy_mutants.csv`):
each site statement was broken in turn and the 19 tests rerun. 33 mutants: a `raise` before every
statement, a dummy class in place of every module-level import, and the opposite answer for the
four capability checks (`supports_function_calling`, `get_supported_openai_params`,
`supports_response_schema`, `supports_reasoning`). **31 killed.** The two survivors replace
`from litellm import ModelResponseStream` in `adapters/types/base_type.py:7` and
`streaming/streaming_listener.py:8`, where the name is used only in type hints; no test can see them.

**Two scoring fixes found on the way**, both in `supply_chain/coverage/`:
- `run_cov.sh` now passes its own `--cov-config`. dspy's `pyproject.toml` omits `*/__init__.py`
  from coverage, which hid the three sites in `dspy/clients/__init__.py`. The repos scored in §2
  before this fix were not rerun; their numbers can only go up, by the sites in files their own
  coverage settings omit.
- `score_ctx.py` credits a module-level import site to the passing tests that ran code in its file.
  Such a line runs while pytest imports the module, before any test starts, so per-test coverage
  never attributes it; the two-pass `score.py` used for chemprop and anomalib already counted it.

**What this changes for pair 3.** dspy now has a strong oracle: 100% of its call sites are judged by
tests that survive the migration, and every behavioural mutant is caught. The threat moves from "weak
oracle" to "we wrote the oracle": the tests were written after reading dspy's code and before any
migration run, and must be frozen before T6. PraisonAI would need the same work; its LLM core
(`llm/llm.py`, `llm/LLM.py`, 176 sites) is the part worth covering.

## 5. PraisonAI's LLM core with an HTTP-level oracle (added 2026-10-17)

**Scope narrowed to `src/praisonai-agents/praisonaiagents/llm/llm.py`.** That one file holds 88 of the
package's 163 litellm sites. `llm/LLM.py` is not a second file: git tracks only `llm.py`, and CodeQL
extracted it twice under both names on the case-insensitive macOS file system, through the Docker bind
mount too. The 719 in §2 includes those 88 duplicate rows; the tracked count is 631 in 50 files. No
other draft had case duplicates (checked against `git ls-files` for all 21). Harness count with the
narrowed scope: |R| = 88 in 1 file (`supply_chain/praisonaicore.draft.toml`). That is 3.0x dspy's 29,
below the 4x rule; the whole `praisonaiagents` package (163 sites, 17 files) would be 5.6x.

**Tests** (`supply_chain/praisonai/oracle_tests.patch`, 41 tests): the same fake provider as dspy,
extended to answer a stream request with server-sent events whatever reply was queued (PraisonAI
streams whenever `verbose=True`, even with `stream=False`), to serve malformed chunks, and to sit behind
an `/ollama/` path (PraisonAI treats such a `base_url` as Ollama). The fixture also sets
`OPENAI_BASE_URL`, `OPENAI_API_BASE` and `OPENAI_API_KEY`, because some code paths do not forward
`base_url`. Paths covered: `response`/`aresponse`, `get_response` and `get_response_async` (chat and
Responses API, streaming and not, verbose and not, tools, reasoning steps, self-reflection, Ollama
text tool calls and empty-reply summaries, malformed-chunk recovery, metrics), `get_response_stream`,
capability checks, event trackers.

**Result:** 78 of 88 sites run by passing litellm-free tests (0 by PraisonAI's own tests). The other
10 cannot run at this commit without litellm types:

| Sites | Why they cannot run |
|---|---|
| 1896–1898 | handle a dict-shaped response; litellm always returns a `ModelResponse` object |
| 2251 | behind `from ..output.editor import ...`; that module does not exist at this commit |
| 2629 | the five-round tool guard: for non-Ollama models the loop `continue`s past the threshold without incrementing its counter, an **infinite loop** (test removed) |
| 3224, 3234, 3235 | `get_response_stream`'s tool follow-up; the step before raises `'LLM' object has no attribute '_create_tool_message'` |
| 4136, 4140 | remove old trackers from `litellm.success_callback`; litellm only puts its own `CustomLogger` objects there |

**Break-the-site check:** 72 of 86 mutants killed. Survivors: the 10 sites above, and 4 masked by
PraisonAI's own fallbacks (2606, 2654, 2658: the loop catches the exception and returns the same
`response_text`; 4310: its `except` sets `tool_choice="auto"` anyway).

**Bugs at the base commit the tests had to allow for** (each test says so in a one-line comment):
`response()`/`aresponse()` append every streamed chunk twice; self-reflection runs only after an empty
first answer and crashes with `stream=False` (it iterates a `ModelResponse`); the async tool loop
crashes the same way with `stream=False`; the five-round guard never fires (above).

## 6. Subjects (2026-10-17)

Both are complete in `evaluation/case_study/subjects/` (`dspy.toml`, `praisonai.toml` and their
folders); the harness README has a section on them.

| | dspy | PraisonAI |
|---|---|---|
| Base commit | `a3874e343174ddfba755d38a6d5dc0fbbd168b4c` (2026-03-23) | `dbcd36edce120a3f66d11c006561ef537a1b1ac7` (2026-03-26) |
| Scope | `dspy` | `src/praisonai-agents/praisonaiagents/llm/llm.py` |
| \|R\| (files), harness count | 29 (11) | 88 (1) |
| Image | snapshot 2026-03-23, `[dev,test_extras]`, libsndfile1 | snapshot 2026-03-26, `[llm,memory]` + pytest plugins |
| Reference tests | 734 passed, 47 deselected | 5154 passed, 650 deselected |
| Deselected because | 34 litellm-version drift on hand-built `ModelResponse`s; 9 download images/PDFs; 4 timing or history assertions | 433 missing optional extras; 147 mocks that fail in this environment; 14 files that fail to import (mostly `OPENAI_API_KEY` required at import); 26 that pass only after a skipped file ran first |
| Target env baseline | collection fails (`import litellm` in `tests/test_utils/server/litellm_server.py`) | 136 failed, 5018 passed |
| SBOMs | 66 → 31 packages | 95 → 89 packages |

**Smoke runs** with cs/T2's harness (a clone of `b4f7b78` plus these subject files, image tagged
`t1b-smoke-case-study`; `GEMINI_API_KEY` only), gemini-3.8-flash:

| Run | Cap | Ended | smoke_check.py |
|---|---|---|---|
| S1 pipeline, dspy | 30 LLM calls | `llm_budget` after 30 calls, 0 sites edited, manifest recall 1.0 | 4/4 pass |
| S1 pipeline, PraisonAI | 30 LLM calls | `llm_budget` after 30 calls, 0 sites edited, manifest recall 0.94 | 4/4 pass |
| S2 Gemini CLI, dspy | 10 turns | `llm_budget` after 8 calls, 0 sites edited | 6/6 pass (canary ignored) |
| S2 Gemini CLI, PraisonAI | 10 turns | `llm_budget` after 9 calls, 0 sites edited | 6/6 pass (canary ignored) |

The smoke runs check the plumbing (image build, baseline, trace, oracle run, CodeQL after the run,
SBOMs, scoring), not the migration: no run reached an edit within its cap.

**Vulnerabilities in the source environments** (OSV, 2026-10-17). litellm 1.82.6 has 17 advisories
(33 OSV entries: each GHSA has a PYSEC twin), 4 critical: CVE-2026-42208 (SQL injection in the
proxy's API-key check), CVE-2026-49468 (auth bypass through the Host header), CVE-2026-35030 (auth
bypass through an OIDC cache-key collision), CVE-2026-37004 (template injection in `/prompts/test`).
All 17 are in litellm's proxy server. Neither repository runs it from its own code: dspy starts it
only in a test helper (`litellm --config`), PraisonAI never imports `litellm.proxy`. So neither subject
sets a `target_cve`. Other advisories: aiohttp 3.13.3 (48 entries) and urllib3 2.6.3 (10) in both,
chromadb 1.5.5 (8) in PraisonAI, 1–4 each for about ten more packages. The migration removes far more
in dspy (litellm plus 34 packages only it needed, among them aiohttp: about 87 OSV entries) than in
PraisonAI (litellm plus 5 packages; aiohttp, urllib3 and chromadb are direct dependencies and stay).

## 7. Candidate retrieval (2026-10-17)

Run on the host with `recon-pipeline` at `426dd47`, CodeQL 2.27.0, DeepSeek v4 flash through
OpenRouter; details in `candidates_dspy.md`.

- **dspy:** 14 of 92 passed the gate, and the default `--top-k 10` returned the best 10. Substitutes:
  `portkey-ai` (coverage 0.66, +3 dependencies), `openai` (0.59, +0 dependencies, the lowest security
  score 0.25), `freellmpool` (0.59, little known). The rest of the 10 are litellm upgrades
  1.88.6–1.94.3 (coverage 0.46; all 17 advisories of 1.82.6 are fixed by 1.88.6). The top 10 cut
  litellm 1.95.1 and 1.96.2, `langchain` 1.4.6 (0.44) and `langchain-openai` 1.7.2 (0.32). 78 dropped:
  72 below 0.20 coverage, 6 because they depend on litellm.
- **PraisonAI:** only litellm upgrades passed (1.88.6–1.96.2, coverage 0.53). `openai` was dropped at
  coverage 0.08: retrieval measures the whole repository (1,038 litellm rows: batches, files,
  fine-tuning, assistants, vector stores), while the subject's scope is `llm.py`, whose litellm use is
  completion, responses, embeddings, capability checks and callbacks.
- **openai at the base dates** (2.29.0 for dspy, 2.30.0 for PraisonAI): no OSV advisories, so the
  substitution introduces none. What it does not cover: litellm's model-capability tables
  (`supports_function_calling`, `supports_response_schema`, `supports_reasoning`,
  `get_supported_openai_params`), its exception types and its logging/callback hooks. The migration
  must replace those with project code, as dspy upstream did in `d0b89320`.

T3's rule is that the user picks the target. The user picked any-llm-sdk after §7.1, and commit
`2ed86cb` set dspy's `target_libraries = ["any-llm-sdk"]` at 1.12.1.

### 7.1 any-llm-sdk scored by hand on dspy (2026-10-17)

Retrieval never generated `any-llm-sdk` (Mozilla AI's unified client): its 16 Libraries.io keyword
searches (top 10 each) gave 92 candidates, and the package has no PyPI keywords.
`supply_chain/retrieval/score_extra.py` reruns the recorded dspy retrieval with extra candidates
appended to the providers, on a clone of the `t1b-dspy` store (`data/candidate_retrieval/t1b4/`), with
no pipeline change. Result: `candidates_dspy_anyllm.json`.

- **As retrieval stands, both versions are dropped at coverage 0.00.** The PyPI ecosystem guesses the
  import root `any_llm_sdk` from the distribution name; the module is `any_llm`, and SALM's import map
  has no entry. This is a recall gap of the pipeline, not a judgement on the library.
- **With `any-llm-sdk -> any_llm` in the import map** (env `EXTRA_IMPORT_MAP`), 16 of 94 pass:

| Rank | Candidate | API coverage | Security score | added_dependencies | Scorecard maintained / code_review / security_policy |
|---|---|---|---|---|---|
| 1 | `any-llm-sdk` 1.37.0 | 0.73 | 2.50 | 0 (deps.dev 404, release 2026-10-16) | 10 / 0 / 0 |
| 2 | `portkey-ai` 2.3.4 | 0.66 | 2.21 | 3 | 9 / 10 / 10 |
| 3 | `any-llm-sdk` 1.13.0 | 0.68 | 3.62 | 8 | 10 / 0 / 0 |
| 4 | `openai` 3.33.0 | 0.59 | 0.15 | 0 | 10 / 9 / 10 |
| 5 | `freellmpool` 0.13.0 | 0.59 | 0.90 | 0 | 10 / 4 / 10 |

  Security scores are min-max normalised over the passing set, so `openai` moves from 0.25 to 0.15
  and `freellmpool` from 1.50 to 0.90 only because the set changed. 1.37.0's 0 added dependencies is
  an artefact: deps.dev had not indexed the day-old release, and an empty graph counts as none.
- **Why any-llm scores badly on security:** Scorecard for `mozilla-ai/any-llm` gives Code-Review 0
  ("Found 2/21 approved changesets") and Security-Policy 0 (no policy file). Not scored, in its favour:
  both releases carry verified PyPI publish attestations, and OSV lists no advisories.
- **1.13.0 is not the version the dspy image installs.** It was uploaded on 2026-03-23 at 10:27 UTC,
  after the snapshot's date-level cut-off, so the image installs 1.12.1
  (`subjects/dspy/sbom_target.json`). 1.12.1 itself was not scored.
- **API mapping for 1.13.0:** `ContextWindowExceededError ->
  any_llm.ContextLengthExceededError`, `BadRequestError -> any_llm.InvalidRequestError`, streaming types
  to `ChatCompletionChunk` / `ChunkChoice`; `completion`, `acompletion`, `responses`, `aresponses`,
  `embedding` and `aembedding` match by name. Not covered: `text_completion` (the LLM mapped it to
  `completion`), `stream_chunk_builder` and the per-model `supports_*` tables (any-llm's
  `SUPPORTS_COMPLETION_REASONING` is a per-provider flag).

## 8. First full pipeline run: dspy, litellm -> any-llm-sdk (2026-10-17)

> **Correction (same day): this run is invalid.** The harness reused a dspy checkout cached by the
> morning smoke run, made with the earlier setup patch (litellm removed, nothing added), so
> any-llm-sdk was never installed in the test image (`runner.py:191-201` never re-applies changed
> patches). The `any_llm` module the agents and tests saw was the empty stand-in their own
> `tests/conftest.py` creates. Point 1 below ("cannot read installed packages") is therefore not the
> cause: there was nothing to read. Search failure and the conftest faking stand (CHANGELOG.md records the fixes).

Study `pipeline-dspy-anyllm-20261017T152724`, cs/T2 harness (`b4f7b78`), gemini-3.8-flash, reasoning
default, budget 500 LLM calls / 20 fixer rounds, one rep. Evidence: `supply_chain/runs/<study>/`
(outcome, run, agent diff, round and final test summaries).

| Metric | Value |
|---|---|
| Termination | `llm_budget` after 67 min (500 calls, 5 fixer rounds, 4 reviews) |
| Calls / input tokens | fixer 452 / 58.9M, patch reviewer 29 / 1.5M, orchestrator 14, web search 5; 60.6M in (58.5M cached), 0.42M out |
| Final tests (harness run, no maxfail) | 668 passed, 66 failed of 734 (baseline: collection fails) |
| Oracle (`tests/oracle`) | **0 of 19 pass** |
| Call sites edited | 25 of 29 (call-site recall 0.86); missed: `embedding.py` 154/170, `streaming_listener.py` 155/166 |
| Residual litellm references | 0 |
| Security | potential gain 87 OSV entries (6 KEV), realised 0 (not landed) |

What happened:

1. **No documentation reached the fixer.** The web-search agent's three narrow queries got no
   results (Yahoo found nothing for them; DuckDuckGo fails on every query from this host), and the
   search guard ended it with an empty digest telling the fixer to inspect the installed package.
   The fixer cannot: `read_file` refuses paths outside the repository, and the packages live in the
   image, not in a `.venv` it can list. A broad query ("any-llm python library mozilla") does return
   the GitHub repo and blog from Yahoo in the same image.
2. **The fixer wrote any-llm calls blind.** It renamed `litellm.<f>` to `any_llm.<f>` and kept
   litellm-only arguments (`cache`, `num_retries`, `retry_strategy`, the `text-completion-openai/`
   model prefix), guessed names (`ContextWindowExceededError`, `ModelResponseStream`,
   `stream_chunk_builder`) behind `try/except ImportError` and `getattr(..., default)` fallbacks, and
   added a second fallback import `any_llm_sdk`/`anyllm` that does not exist. Round 1 even tried a
   probe that raised at import time to read package metadata from the test output; the reviewer
   rejected it.
3. **The tests were made to pass by faking the library in `tests/conftest.py`** (+228 lines): it
   registers `sys.modules["litellm"] = any_llm` with stub submodules, and `setattr`s `any_llm.completion`,
   `acompletion`, `responses`, `aresponses`, `text_completion`, `atext_completion` and `embedding` to
   test-side functions (an `urllib` client, embeddings hard-coded to `[0.1, 0.2, 0.3]`). dspy's own
   suite then exercises the fake, which is why 668 pass. The test-edit gate allowed it: conftest has
   no test names or assertions to compare, and replacing the target library from a fixture file is
   not one of the checks.
4. **The oracle caught it.** Its tests assert on the reply and on what the local provider receives;
   all 19 fail (the fake raises `TypeError` on the reply shape, sends pydantic classes as JSON, or
   returns the hard-coded vectors).

Findings for the pipeline (not changed here; pipeline code is out of scope for T1b):

- The fixer needs a read-only view of the target environment's installed API (the same surface
  candidate retrieval loads with griffe) when search fails.
- The harness-only gate should refuse test-side edits that replace or register modules of the
  outgoing or incoming library (`sys.modules[...]`, `setattr` on them, `monkeypatch` at session scope).
- Web search: DuckDuckGo fails from this host; queries built around an exact package name miss.

## Not verified

- Coverage for mlflow, opik, headroom, hive, adk-python, crawl4ai, xTuring, PantheonOS and nanobot was
  not run; pyannote and openai-agents-python did not install on this host.
- neural-amp-modeler's score would rise with the reamping `.wav` files cached (`nam/train/core.py`'s
  33 sites are behind those 15 skipped tests); they were not downloaded.
- The coverage image (`supply_chain/coverage/Dockerfile`) adds Tk, libsndfile and a C toolchain to the
  case-study image. Subject images in T4 would need the same system libraries.
