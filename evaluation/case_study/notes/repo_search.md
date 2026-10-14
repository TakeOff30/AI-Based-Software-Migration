# T1 — Repository search

Search dates 2026-10-11 to 2026-10-13. Task definition: `CASE_STUDY_TASKS.md`, section T1.

## Decision

**Pair: chemprop (smaller) + anomalib (bigger), migrating off Lightning.** This replaces the plan's
litellm subject and its priority CVE. The sections below explain why.

| | chemprop | anomalib |
|---|---|---|
| Repository | [chemprop/chemprop](https://github.com/chemprop/chemprop) | [open-edge-platform/anomalib](https://github.com/open-edge-platform/anomalib) |
| What it does | predicts molecule properties with a directed message passing network | finds defects in images, trained on normal images only (25 image + 2 video algorithms) |
| Stars, licence | 2500, MIT (GitHub shows NOASSERTION; `LICENSE.txt` is MIT) | 6241, Apache-2.0 |
| Base commit | `673a87cacc735ebf083e940f389aab0403b182a2` (2026-04-07) | `f19431f1ae54a1ac9624c916898251fc8044c39d` (2026-05-01) |
| Lightning pin | `lightning >= 2.0` | `lightning>=2.6,!=2.6.2,!=2.6.3  # Malicious supply chain attack (Shai-Hulud)` |
| Installs at the base date | `lightning` 2.6.1 (+ `pytorch-lightning` 2.6.1, a dependency of `lightning`) | same |
| Priority CVE | CVE-2026-58659 | CVE-2026-58659 |
| CVE entry point | `chemprop/cli/train.py:1911` and `:1950` `load_from_checkpoint` → `models/model.py:292` → `super().load_from_checkpoint` | `src/anomalib/engine/engine.py:857` `model.__class__.load_from_checkpoint(ckpt_path, weights_only=False)` |
| CodeQL \|R\| (files in R) | 403 (19) | 1116 (102); first measured as 1546 (138), see caveats |
| files_total | 67 | 562 |
| Scope (draft) | `chemprop` | `src/anomalib` |
| Tests | pytest, 46 files: unit, 11 integration (train small models), 10 CLI end to end; 220 MB local data in `tests/data`, no URLs in test code | pytest, 98 files; `tests/conftest.py` generates dummy datasets on disk |

Not archived, not in TimeMachine-bench (1145 repos checked by `repo_name`).

**The vulnerability.** The trigger is the supply-chain attack on `pytorch-lightning` 2.6.2 and 2.6.3:
two releases with a credential stealer, CVE-2026-44484
([GHSA-w37p-236h-pfx3](https://github.com/advisories/GHSA-w37p-236h-pfx3), published 2026-04-30). That
is why a team would stop trusting the library and leave it, rather than upgrade. The vulnerability the
migration removes is a separate developer bug in the clean releases: CVE-2026-58659
([GHSA-qqmf-gpg7-g8gw](https://github.com/advisories/GHSA-qqmf-gpg7-g8gw), high, CVSS 7.8, `lightning`
< 2.6.6, fixed in 2.6.6). When `load_from_checkpoint` reads a checkpoint, Lightning's `_load_state`
imports and runs the module named in the `_instantiator` hyperparameter. A crafted checkpoint therefore
runs code, even with `weights_only=True`. Neither base commit ever installs 2.6.2 or 2.6.3: chemprop's
base predates the attack, and anomalib's excludes them.

**Dependencies resolve at the base-commit date.** Each subject's Dockerfile points pip at the PyPI
time machine for its own date (`PIP_INDEX_URL=http://localhost:5000/snapshot/2026-04-07` for
chemprop, `.../2026-05-01` for anomalib) instead of the shared 2026-10-01. Both pins only set a
minimum, so at 2026-10-01 they would install the fixed 2.6.6. At the base date they install what a
developer really got that day. Verified from PyPI upload dates: the newest `lightning` on both dates
is 2.6.1 (2.6.4 came out on 2026-05-20; 2.6.2 and 2.6.3 are deleted).

## Caveats for T3 and T4

- **Size ratio 2.8x** (1116 / 403), below the "≥ 4x" rule. The pair was approved on the first count, 1546 (3.8x). That count included 430 sites CodeQL extracted twice on macOS under capitalised paths that do not exist in the repo (`models/image/Ganomaly/` next to the real `ganomaly/`); the file system ignores case, so imports such as `anomalib.models.image.Ganomaly` resolved to the real files. `anomalib.draft.R_pre.csv` now keeps only rows on tracked files. Measurements in the Linux container are not affected. geti (1460 -> 1315) and NeMo (13197 -> 13053) had the same inflation.
- **The project's own code also loads pickles unsafely.** chemprop calls
  `torch.load(..., weights_only=False)` at `models/model.py:239` and `:302`, and `chemprop/conf.py:11-13`
  forces `weights_only=False` for Lightning ≥ 2.6. anomalib does the same in
  `deploy/inferencers/torch_inferencer.py:221`. Leaving Lightning removes CVE-2026-58659, but a
  malicious checkpoint can still run code through these calls unless the migration also switches them
  to `weights_only=True`. The write-up should say "the CVE is removed", not "loading is now safe".
- **CodeQL counts every `self.<attribute>` access inside a `LightningModule` subclass**
  (`self.hparams`, `self.trainer`, `self.log`). That is why |R| is large. Moving off Lightning does
  restructure those classes, so the count is partly fair.
- **anomalib's integration test fits every model with default arguments.** PatchCore's default backbone
  `wide_resnet50_2` downloads pretrained weights at test time. For an offline success gate, T4 must
  cache those weights in the image, or gate on the unit tests only.
- **chemprop's tests use `pl.Trainer` / `.fit(` about 90 times**, so the migration must also change
  tests (harness-only test-edit rule).
- **Not verified:** neither test suite has been run. It is not checked whether Lightning's
  `Trainer(ckpt_path=...)` restore path also reaches `_instantiator`; the confirmed entry point is
  `load_from_checkpoint`.

## How the search reached this pair

1. **litellm, first search** (repo runs litellm's proxy from Python, dependencies resolved at
   2026-10-01). Four repos ship an affected litellm and run the proxy: RouteIQ (0 stars, |R| 643),
   airlock (1 star, 488), rllm (5.9k stars, 9) and CORAL (1.1k stars, 3). None gave a pair that is both
   well known and the right size. Details in the appendix.
2. **Other vulnerabilities considered.**
   - python-jose: CVE-2026-85394 ([GHSA-3qf3-8w2g-rqmx](https://github.com/advisories/GHSA-3qf3-8w2g-rqmx)),
     critical, no fix. Dropped because the user wanted a supply-chain trigger.
   - mistralai: 2.4.6 shipped a dropper ([GHSA-wx9m-wx4f-4cmg](https://github.com/advisories/GHSA-wx9m-wx4f-4cmg)).
     Clean releases have no CVE, and the largest well-known user (inspect_ai) has 21 import lines.
3. **Lightning, pinned repos** (Sourcegraph: 876 repos that call `load_from_checkpoint` and pin
   Lightning with an upper bound). CodeQL at HEAD: mattergen 58, uni2ts 517, solo-learn 860, boltz 889,
   kraken 1248, geti 1460, mmf 2445, NeMo 13197. mattergen is pinned to `pytorch-lightning==2.0.6`
   (CVE-2026-31221), but pairing it with anomalib mixes two package names, two CVEs and two torch stacks.
4. **An external report** proposed mem0 + crewAI (litellm) and chemprop + anomalib (Lightning). Its
   pins were already fixed releases, its call-site counts were not CodeQL counts, and mem0 and crewAI
   only use the litellm SDK, so the proxy CVEs are not reachable from their code. At their last
   vulnerable commits, CodeQL gives mem0 8, crewAI 62, chemprop 403, anomalib 1116 (after the recount below).
5. **litellm, second search** (dependencies resolved at the commit date, last commit before
   2026-05-13, so any release below 1.84.0 counts through CVE-2026-49468). 73 repos scanned; 44 had no
   proxy import in production code, 7 were copies of litellm. The best litellm pair was rllm (|R| 9) +
   open-bias (144 stars, |R| 235 at `603eeda2`, 2026-04-11, litellm 1.83.4). Not chosen: open-bias is
   little known.

Draft subject files in this folder are for measuring only: SBOMs point at nanobot's files, and
`target_libraries` is a placeholder until T3. `chemprop.draft.toml` and `anomalib.draft.toml` are the
chosen pair. The litellm drafts (`routeiq`, `airlock`, `rllm`, `coral`) are kept as evidence. Each
`*.R_pre.csv` and `*.measured.json` is the CodeQL output of `run --measure-only`.

## Approval

User, 2026-10-13: "go with chemprop + anomalib"

## Appendix: first litellm search

### The litellm affected range is narrower than "< 1.83.7"

The advisory lists `>= 1.81.16, < 1.83.7` for CVE-2026-42208 / GHSA-r75f-5x8p-qvmc
(source: https://api.github.com/advisories/GHSA-r75f-5x8p-qvmc). A repository on litellm 1.81.15 or
older is not affected. Every finalist below is inside the range: 1.82.3, 1.83.0, 1.83.4.

The pin has to stop pip or uv from resolving past 1.83.6 at the 2026-10-01 snapshot. A floor such as
`litellm[proxy]>=1.50` resolves to a patched release (about 1.10x) and does not count. An exact pin, an
upper bound, a uv override, or a lockfile installed with `--frozen` counts.

### How the first litellm search ran

1. GitHub code search (Python): `"from litellm.proxy"`, `"litellm.proxy.proxy_server"`,
   `"from litellm.proxy._types import UserAPIKeyAuth"`, `"user_api_key_auth"`, up to 1000 results each.
   Most hits are forks or copies of litellm itself.
2. GitHub code search (manifests): `"litellm[proxy]==<v>"` for every affected 1.81.16–1.83.0 release,
   plus `litellm<=1.82.6`, `litellm==1.82.6`, `litellm<1.82.7`, `litellm==1.82.3`, `litellm==1.83.0`
   in `pyproject.toml` and `requirements.txt`. 235 repositories; shallow-cloned and grepped for
   `^\s*(from|import) litellm\.proxy`. Only CORAL, rllm and their copies matched. CodebrewRouter
   matched too, but it is a C# project that keeps a copy of litellm under `Docs/research`.
3. Sourcegraph (`lang:python litellm.proxy`, `lang:python UserAPIKeyAuth`, `fork:no`): 72 repositories,
   then intersected with Sourcegraph manifests pinning `1.8[123].x`. The intersection was CORAL,
   rllm, crawl4ai, NeMo Evaluator, ArbiterOS and dd-trace-py. The last four do not import `litellm.proxy`
   in production code.
4. For each remaining candidate, walked the git history of `pyproject.toml` / `uv.lock` /
   `requirements*.txt` to find commits whose resolved litellm is affected.
5. Finalists measured with the harness's own count (`run --measure-only` on the draft TOMLs in this
   folder, CodeQL 2.27 on the host). `files_total` counts the whole repository; `|R|` counts only
   inside `scope`. TimeMachine-bench (1145 repos, `repo_name` field) contains none of the candidates.
   It does contain `xonsh/coral`, which is a different project.

Counts: "grep imp" = lines `from litellm…` / `import litellm…` outside tests, examples and docs.
CodeQL `|R|` is much larger than grep. It counts every call and attribute access on a value that
comes from litellm, for example each `verbose_proxy_logger.info(...)` call.

### Candidates (first litellm search)

| Repo | Stars | Licence | Last push | litellm at base commit | Proxy use from Python (file:line) | grep imp / proxy | CodeQL \|R\| (files in R) | files_total | Tests | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| [baladithyab/RouteIQ](https://github.com/baladithyab/RouteIQ) | 0 | MIT | 2026-08-28 | `litellm==1.82.3` (pyproject + uv.lock) | builds its gateway on the proxy app: `gateway/app.py:562` `import litellm.proxy.proxy_server`, `:568` `await _proxy_server.initialize(...)`, `:820` / `:908` `from litellm.proxy.proxy_server import app`; key auth `rbac.py:243` and `routes/__init__.py:34` `from litellm.proxy.auth.user_api_key_auth import user_api_key_auth`; `router_decision_callback.py:191` `llm_router` | 48 / 18 | **643** (38); 17 proxy sites | 127 | pytest; 91 unit files (`make test` = `pytest tests/unit`) offline; integration tests auto-skip without the local Docker stack (`tests/conftest.py`) | **bigger** |
| [coreyt/airlock](https://github.com/coreyt/airlock) | 1 | Apache-2.0 | 2026-10-10 | `litellm 1.83.4` in uv.lock (2026-04-09 → 2026-06-14; 1.82.0 before); pyproject floor `>=1.55,!=1.82.7,!=1.82.8` | extends a proxy deployment with Python guardrails/callbacks (`CustomGuardrail`, `CustomLogger`, `DualCache`); only one `litellm.proxy` import at the base: `sitecustomize.py:29` (MCP server manager) | 49 / 1 | 488 (30); 1 proxy site. Earlier commits: 258 at 4e9e58d, 361 at 15c766a | 96 | pytest; `live`/`harness` markers excluded by default | alternative bigger; weak proxy evidence; affected only via the lockfile |
| [rllm-org/rllm](https://github.com/rllm-org/rllm) | 5869 | Apache-2.0 | 2026-10-09 | `litellm[proxy]>=1.83.0` + `[tool.uv] override-dependencies = ["litellm[proxy]==1.83.0"]`; resolves to 1.83.0 at the snapshot (`uv pip compile --exclude-newer 2026-10-01`) | runs a proxy for evaluation: `rllm/eval/_litellm_server.py:27` `from litellm.proxy.proxy_server import app`, `:28` `initialize`, `:57` `await initialize(config=...)` | 5 / 2 | 9 (3); 2 proxy sites | 399 | pytest, 94 files; `tests/conftest.py` stubs torch and PIL, so it runs without a GPU | closest smaller, below the 15–40 band |
| [Human-Agent-Society/CORAL](https://github.com/Human-Agent-Society/CORAL) | 1062 | Apache-2.0 | 2026-09-08 | `litellm[proxy]==1.82.3` (pyproject) | `coral/gateway/server.py:16` `from litellm.proxy.proxy_server import app`, `:17` `initialize`, `:81` `initialize(...)` | 2 / 2 | 3 (1) | 1252 | pytest, 50 files | too small |
| [open-bias/open-bias](https://github.com/open-bias/open-bias) | 143 | Apache-2.0 | 2026-10-07 | `litellm[proxy]>=1.50.0`, no lockfile → patched at the snapshot | `openbias/proxy/server.py:204` `from litellm.proxy.proxy_server import app`, `:207` sets `proxy_server.llm_router`; `proxy/hooks.py:40` `UserAPIKeyAuth` | 10 / 4 | 235 (7) | 100 | pytest | rejected: not affected |
| [headroomlabs-ai/headroom](https://github.com/headroomlabs-ai/headroom) | 75060 | Apache-2.0 | 2026-10-11 | `litellm==1.82.3` from 2026-06-08 to 2026-09-13 | only `headroom/integrations/asgi.py:17`, which is inside a docstring usage example | 33 / 0 (code) | — | — | pytest | rejected: does not run the proxy |
| [microsoft/agent-governance-toolkit](https://github.com/microsoft/agent-governance-toolkit) | 6417 | MIT | 2026-10-11 | `litellm[proxy]>=1.40` → patched | `policy-engine/sdk/python/.../_adapters/litellm.py:245` imports `litellm.proxy.proxy_server` lazily | 2 / 1 | — | — | pytest | rejected: not affected, tiny |
| [whiteducksoftware/flock](https://github.com/whiteducksoftware/flock) | 121 | MIT | 2026-10-11 | 1.83.7+ since 2026-05-11 | 1 proxy import | 4 / 1 | — | — | pytest | rejected: not affected, tiny |
| [codemie-ai/codemie](https://github.com/codemie-ai/codemie) | 20 | Apache-2.0 | 2026-10-09 | 1.83.0 (poetry.lock, 2026-04-14 → 05-19) | none: the `litellm.proxy*` names are its own `codemie.enterprise.litellm.proxy_router` module | 5 / 0 | — | — | pytest | rejected: does not run the proxy |
| [Wonki4/llm-ops](https://github.com/Wonki4/llm-ops) | 8 | Apache-2.0 | 2026-10-08 | no pin found | callbacks under `deploy/litellm-callbacks/` | 7 / 0 | — | — | pytest | rejected |
| [eduardopessin/litellm-mysubs](https://github.com/eduardopessin/litellm-mysubs) | 2 | MIT | 2026-10-09 | `litellm[proxy]>=1.70` (created 2026-09-18) | 7 proxy lines | 31 / 7 | — | — | pytest | rejected: not affected |
| [jLAM-ERR/corp-llm-gateway](https://github.com/jLAM-ERR/corp-llm-gateway) | 6 | Apache-2.0 | 2026-10-09 | 1.85+ (created 2026-05-07) | 5 proxy lines | 18 / 5 | — | — | pytest | rejected: not affected |
| [benchflow-ai/benchflow](https://github.com/benchflow-ai/benchflow) | 355 | Apache-2.0 | 2026-10-11 | 1.88.0rc1+ since the first pin | 2 proxy lines | 12 / 2 | — | — | pytest | rejected: not affected |
| [chopratejas/tokview](https://github.com/chopratejas/tokview), [sunblaze-ucb/exploitgym](https://github.com/sunblaze-ucb/exploitgym), [counterbranch/apparitor](https://github.com/counterbranch/apparitor) | 78 / 1157 / 2 | MIT / Apache-2.0 / Apache-2.0 | 2026-09/10 | `>=1.86` or later | 1–2 proxy lines | ≤ 12 / ≤ 2 | — | — | pytest | rejected: not affected |
| [SRGSSR/srgssr-zh-hackathon-2026](https://github.com/SRGSSR/srgssr-zh-hackathon-2026), [Colton-z/AstraBox](https://github.com/Colton-z/AstraBox), [DevelopSolutionsLLC/ailocal](https://github.com/DevelopSolutionsLLC/ailocal) | 2 / 15 / 3 | Apache-2.0 | 2026-09/10 | no pin, created after 2026-06 | various | — | — | — | few or none | rejected: not affected |
| [TracecatHQ/tracecat](https://github.com/TracecatHQ/tracecat), [toby-bridges/api-relay-audit](https://github.com/toby-bridges/api-relay-audit), [Acture/trapi2litellm](https://github.com/Acture/trapi2litellm) | 3831 / 875 / 0 | AGPL-3.0 | — | — | — | — | — | — | — | rejected: licence |
| [ViBench/vibench-public](https://github.com/ViBench/vibench-public), [ma-abdellaoui/anonymice](https://github.com/ma-abdellaoui/anonymice), ~40 `*/litellm` forks | — | — | — | — | — | — | — | — | — | rejected: they contain a copy of litellm |

### First-search recommendation (superseded by the Decision above)

**Bigger: RouteIQ** at `1372463795e294fb5a10bb39828ed2fb09e29f8d` (2026-06-15). This is the last commit
before the upgrade to litellm 1.89.0 in `2cfe594`.
- The whole project is a gateway built on the proxy app. It calls `proxy_server.initialize`, mounts
  the proxy `app`, reads `llm_router`, and reuses `user_api_key_auth`, which is the API-key check that
  contains the SQL injection. So the priority CVE is reachable from the repository's own code.
- `|R|` = 643 in 38 files, about 590 of them `verbose_proxy_logger.*` logging calls. The remaining
  ~50 are real API uses (Router, `acompletion`, proxy app, auth). Draft scope: `src`.
- Exact pin `litellm==1.82.3`. Dependencies resolve at the snapshot
  (`uv pip compile pyproject.toml --extra dev --exclude-newer 2026-10-01` gives `litellm==1.82.3`).
- Weakness: 0 stars, one author. MIT licence, not archived.

**Smaller: no repository meets every criterion.** Among repositories that both run the proxy from
Python and pin an affected release, the CodeQL sizes are 3 (CORAL), 9 (rllm), 488 (airlock) and
643 (RouteIQ). Nothing falls in the 15–40 band. The closest is **rllm** at
`4e828c81680e5a85b638ceedeaf09d1e90109ca8` (2026-10-08):
- It launches a litellm proxy for evaluation (`rllm/eval/_litellm_server.py`). `|R|` = 9 in 3 files,
  2 of them proxy sites. Draft scope: `rllm`.
- litellm resolves to 1.83.0 only through the `[tool.uv] override-dependencies` pin. A plain
  `pip install` would pick a patched release, so T4's Dockerfile must install with uv.
- 5869 stars, Apache-2.0, active. 94 offline test files, with torch and PIL stubbed in `conftest.py`.
- Ratio to RouteIQ: 71x, so the "≥ 4x" condition holds by a wide margin.

The other option is to accept airlock (|R| 488) as the "smaller" repo against RouteIQ (643). The size
difference would then be small, and airlock's proxy evidence at its base commit is one import.

