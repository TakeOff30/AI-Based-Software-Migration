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
| [stanfordnlp/dspy](https://github.com/stanfordnlp/dspy) | 38,661 | MIT | 2026-10-16 | 1.82.6 (`>=1.64.0`: yes) | pin `<=1.82.6` (`66e33399`, 03-24), then refactors that take litellm out of adapters (`d0b89320`, 03-27) | 29 (11) | **10% / 62%** | pytest, 708 passed | yes | yes (needs libsndfile) |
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
attack day. Ratio 25x. The oracle is weak: dspy 10% TPL-free (62% any), PraisonAI 6% (16% in its
agents package). Most of PraisonAI's call sites (`capabilities/*`, `llm/LLM.py`) are thin pass-throughs
to litellm functions that no offline test calls. A "tests pass" result here would mostly say that
nothing imports litellm any more, not that the behaviour is kept.

Compared with the current pair: pair 2 fixes the size rule but has a weaker oracle and a weaker
exposure story; pair 3 has the strongest supply-chain story (litellm, a famous incident, both repos
reacted) but the weakest oracle. If the oracle decides, pair 1 stays.

## Not verified

- Coverage for mlflow, opik, headroom, hive, adk-python, crawl4ai, xTuring, PantheonOS and nanobot was
  not run; pyannote and openai-agents-python did not install on this host.
- neural-amp-modeler's score would rise with the reamping `.wav` files cached (`nam/train/core.py`'s
  33 sites are behind those 15 skipped tests); they were not downloaded.
- The coverage image (`supply_chain/coverage/Dockerfile`) adds Tk, libsndfile and a C toolchain to the
  case-study image. Subject images in T4 would need the same system libraries.
