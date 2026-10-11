# T1 — Repositories that run litellm's vulnerable proxy

Search date 2026-10-11. Task definition: `CASE_STUDY_TASKS.md`, section T1.

## The affected range is narrower than "< 1.83.7"

The advisory lists `>= 1.81.16, < 1.83.7` for CVE-2026-42208 / GHSA-r75f-5x8p-qvmc
(source: https://api.github.com/advisories/GHSA-r75f-5x8p-qvmc). A repository on litellm 1.81.15 or
older is not affected. Every finalist below is inside the range: 1.82.3, 1.83.0, 1.83.4.

The pin has to stop pip or uv from resolving past 1.83.6 at the 2026-10-01 snapshot. A floor such as
`litellm[proxy]>=1.50` resolves to a patched release (about 1.10x) and does not count. An exact pin, an
upper bound, a uv override, or a lockfile installed with `--frozen` counts.

## How the search ran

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

## Candidates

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

## Recommendation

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

## Draft subject files

`routeiq.draft.toml`, `rllm.draft.toml`, `airlock.draft.toml`, `coral.draft.toml` in this folder.
They are for measuring only: SBOMs point at nanobot's files, `target_libraries = ["openai"]` is a
placeholder until T3, and there is no Dockerfile or setup patch. The `*.R_pre.csv` and
`*.measured.json` next to them are the CodeQL rows and counts from `--measure-only`.

## Approval

Pending.
