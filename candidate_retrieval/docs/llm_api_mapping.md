# LLM-based cross-library API mapping: state of the art

Research note for the API-coverage gate in `candidate_retrieval/ranking/gate.py`. Written October 2026.
Every claim points to a source in section 5. Numbers are the ones each paper reports, unless marked "computed here".

## 1. What cross-library API mapping is

**1.1 API mapping pairs each used API of the source library with the API of the target library that does the same job.**
A project migrates from library A to library B when B does the same job as A (two libraries like this are called *analogical libraries*).
The developer has to find, for each A API the code uses, the B API that replaces it.
That list of pairs is the *API mapping*. For Flask to FastAPI it contains pairs such as `flask.Flask -> fastapi.FastAPI`, `flask.abort -> fastapi.HTTPException`, `flask.redirect -> fastapi.responses.RedirectResponse`.
The literature uses the mapping for two jobs. The first is recommending replacement APIs to a developer ("API mapping only"). The second is rewriting the code ("full code migration"), where the mapping is an intermediate step or stays implicit inside the LLM.

**1.2 A mapping is often not one-to-one.**
The Python migration taxonomy PyMigTax (Islam et al., FSE 2024) labels each mapping with a *cardinality*: one-to-one, one-to-many (one source API becomes several target APIs), many-to-one, many-to-many, and one-to-zero (the source API is removed with no replacement).
It also labels *properties* such as "argument transformation".
In PyMigBench 2.0, 29% of function-to-function mappings need argument transformation and 28% need added arguments. In 40% of library pairs, at least one mapping involves something other than a function call: an attribute, a decorator, a type or an exception. [S1]

**1.3 Matching by name fails because most mapped APIs have different names.**
PyMigBench 2.0 reports that 65% of real API mappings involve program elements with different names. [S1]
Teyton et al. give a Java example: Apache Commons `Validate.notNull` maps to Guava `Preconditions.checkArgument`. Neither the names nor the docs make that pair obvious. [S14]
This explains the result in our gate. Flask `abort` and FastAPI `HTTPException` share no name, so a name-only check counts the member as missing.

## 2. Overview of the approaches

"Mapping only" = outputs API pairs. "Full migration" = outputs rewritten code. "Library-level" = recommends a whole library, not API pairs.

| Approach | Citation | Kind | Input | Output | LLM(s) | How a mapping is checked | Dataset | Lang. | Headline result (as reported) |
|---|---|---|---|---|---|---|---|---|---|
| **Pig** | Kang, Oh, An, Oh. *Pig: Leveraging LLMs for Python Library Migrations.* PACMSE 3 (FSE 2026), Distinguished Paper. [S2] | Full migration, with an explicit per-API candidate step | One Python file, the source APIs to migrate, source and target library | Migrated file | 7 open models via Ollama: qwen2:7b, gemma2:9b, llama3.1:8b, qwen3:32b, gemma3:27b, deepseek-r1:32b, gpt-oss:20b | Candidates come from the real target API set (name, module path, parameter names). Generated import paths are checked against the target library and repaired. Success judged manually. | 364 API tasks in 69 files from PyMigBench 2.0, plus 81 APIs from commits after April 2025 | Python | Correct APIs, average over models: 132.7 to 203.7 of 364 (+53.5%). Best model gpt-oss:20b: 243 of 364. Post-cutoff set: +38.3%. |
| **LLM empirical study** | Islam, Jha, Mahmoud, Akhmetov, Nadi. *An Empirical Study of Python Library Migration Using LLMs.* ASE 2025. [S3] | Full migration (zero-shot) | Whole file plus the two library names. No docs, no examples. | Migrated file | Llama 3.1 70B, GPT-4o mini, GPT-4o | Compared with the developer's change in PyMigBench (manual). Unit tests on 25 migrations that have covering tests. | PyMigBench (321 migrations, 2,989 code changes) plus 10 unseen repos | Python | Correct code changes: 89% / 89% / 94%. Fully correct migrations: 26% / 49% / 57%. Same test result as developer: 36% / 52% / 64%. |
| **MigrateLib** (earlier name PyMigTool) | Islam, Jha, Mahmoud, Nadi. *MigrateLib: a tool for end-to-end Python library migration.* arXiv 2510.08810 (v3, Feb 2026). [S4] | Full migration (tool) | Python repository, source and target library | Migrated repository | GPT-4o (2024-11-20) | Runs the test suite before and after. Static and dynamic post-processing (merges code the LLM skipped, propagates `async`). No explicit mapping, no API-existence check. | 717 migrations in 175 repos, 48 library pairs | Python | 32% of migrations fully correct with no developer help. For more than half of the rest, at most 14% of changes are left to the developer. |
| **MigMate** | Kebede, Mahmoud, Islam, Nadi. *MigMate: A VS Code Extension for LLM-based Library Migration.* IDE '26 workshop. [S5] | Full migration (IDE front end for MigrateLib) | Project, source and target library | Diff preview the developer accepts per change | GPT-4o mini by default | Test suite before and after | User study, 8 students, requests->httpx and tablib->pandas | Python | Task time down about 60% |
| **HaPiM** | Zhou, Wang, Xu, Yao, Pan, Xu, Ma. *Hybrid API Migration: A Marriage of Small API Mapping Models and LLMs.* Internetware 2023. [S6] | Mapping model, then LLM rewrites the call | Source API call code | Target API code | Not verified (full text behind ACM bot check) | The small model's mappings go into the prompt. Further checks not verified. | Cross-library Java and Java-to-C# (per Pig's related work) [S2] | Java, C# | Abstract says it beats prior approaches. Numbers not verified. |
| **Spell** | Ramos, Gamboa, Lynce, Manquinho, Martins, Le Goues. *Spell: Synthesis of Programmatic Edits using LLMs.* arXiv 2602.01107, 2026. [S7] | Full migration via generated rewrite rules | Source and target library pair | PolyglotPiranha transformation scripts | gpt-4o-mini (data), gpt-4 (synthesis) | Generated tests must pass on both the original and the migrated code (at least 60% line coverage). Applied to 18 real projects. | Own: 870 validated examples, 10 library pairs (argparse->click, requests->httpx, ...) | Python | 61.6% one-shot script correctness. Beats the earlier rule tool Melt. |
| **ChatGPT first results** | Almeida, Xavier, Valente. *Automatic Library Migration Using LLMs: First Results.* ESEM 2024. [S8] | Full migration (prompting study) | One app, three prompt styles | Migrated code | ChatGPT | Test suite | 1 app, SQLAlchemy 1 to 2 (a version upgrade, not a library swap) | Python | One-shot prompt passed all tests. Zero-shot did not. |
| **Copilot agent mode** | Almeida, Xavier, Valente. *Using Copilot Agent Mode to Automate Library Migration.* arXiv 2510.26699, 2025. [S9] | Full migration (agent) | Repository plus instruction file | Migrated repository | GitHub Copilot agent (GPT-4o) | Test suite, Pyright error count | 10 repos, SQLAlchemy 1 to 2 (version upgrade) | Python | Median migration coverage 100%, but median test pass rate only 39.75% |
| **LibRec** | Han, Wang, Gu, et al. *LibRec: Benchmarking Retrieval-Augmented LLMs for Library Migration Recommendations.* arXiv 2508.09791, 2025. [S10] | Library-level (which library, not which API) | Source library plus migration intent | Ranked target libraries | 10 models, incl. GPT-4, Claude 3.7 Sonnet, DeepSeek-R1 | Ranked against ground truth | LibEval: 2,888 migration records, 2,324 Python repos | Python | Best: Claude 3.7 Sonnet, Precision@10 79.2%, MRR 65.2% |
| **ApiRAT** (adjacent) | Wang, Qiu, Gu, Shen. *ApiRAT.* arXiv 2504.14852, 2025. [S11] | Cross-language code translation with retrieved API mappings | Program plus tests | Translated program | StarCoder, GPT-3.5-Turbo, GPT-4o-mini | Generated tests | CodeNet, AVATAR | Java <-> Python | +4% to +15.1% computational accuracy |
| **DAG++** (adjacent) | Jain, Kwiatkowski, Ray, Ramanathan, Kumar. *On Mitigating Code LLM Hallucinations with API Documentation.* arXiv 2407.09726, 2024. [S12] | Not migration: API-call generation | Task description | Code calling cloud APIs | Several code LLMs, incl. GPT-4o | Looks the generated API up in an API index. Retrieves docs only when the API is missing or confidence is low. | CloudAPIBench (622 tasks) | Python | GPT-4o makes only 38.58% valid calls to rarely used APIs without help |
| *Pre-LLM baselines* | | | | | | | | | |
| **SimilarAPI** | Chen, Xing, Liu, Ong. *Mining Likely Analogical APIs across Third-Party Libraries via Large-Scale Unsupervised API Semantics Embedding.* IEEE TSE 2021 (ICSE 2020 demo). [S13] | Mapping only | Usage sequences, names, comments of 2.8M methods | Ranked analogical APIs | None (embeddings) | None at query time | 111 Java library pairs, 583,501 APIs | Java | Beats IR and other deep-learning baselines (numbers not in the abstract) |
| **KGE4AR** | Liu, Yang, Lou, Peng, Zhou, Du, Yang. *Recommending Analogical APIs via Knowledge Graph Embedding.* ESEC/FSE 2023. [S15] | Mapping only | API documentation | Ranked analogical APIs | None (knowledge-graph embedding) | None | KG of 35,773 Java libraries | Java | MRR +47.1% to +143.0% over doc-based baselines when the target library is known |
| **RAPIM** | Alrubaye, Mkaouer, Khokhlov, Reznik, Ouni, Mcgoff. Applied Soft Computing 2020. [S16] | Mapping only | Past migrations, signatures, docs | Method mappings | None (learning-to-rank) | None | 8 migrations from 57,447 Java projects | Java | 87% average accuracy |
| **Teyton et al.** | Teyton, Falleri, Blanc. *Automatic Discovery of Function Mappings between Similar Libraries.* WCRE 2013. [S14] | Mapping only | Migration commits in other projects | Function mappings | None | Mined from real migrations | Java projects | Java | Not verified (only the slides were opened) |
| **MigrationHelper / MigrationAdvisor** | He, Xu, Ma, Xu, Liang, Zhou. *A Multi-Metric Ranking Approach for Library Migration Recommendations.* SANER 2021; ICSE 2021 demo. [S17] | Library-level | Dependency change histories | Ranked target libraries | None | Ranked against ground truth | GT2014 and own Java ground truth | Java | Repo README reports the metrics table (e.g. Teyton baseline MRR 0.73 on GT2014) |
| **SALM** | Gu, He, Zhou. *Self-Admitted Library Migrations in Java, JavaScript, and Python Packaging Ecosystems.* SANER 2023. [S18] | Dataset and study, not a tool | Commit messages | 5,805 migrations, 640 library pairs | None | NLP heuristics | Own | Java, JS, Python | Used as a source of library pairs by later work |

## 3. The important approaches

**3.1 Pig is the closest published match to our gate: Python, per-API, real target API, LLM picks the mapping.**
Pig handles one Python file at a time [S2].
It first cuts the file into one small task per source API (*API-level slicing*: keep only the statements that feed or use that one call).
Cutting the file this way alone raised success by 35.9% over giving the LLM the whole file.
For each source API it then ranks every API of the installed target library. An API is the triple (name, module path, parameter names).
Names are compared with Ratcliff/Obershelp string similarity (Python `difflib`). Parameter lists are compared by the best one-to-one pairing of parameter names (Hungarian algorithm), with a penalty when the lists differ in length.
The top 3 candidates go into the prompt. The prompt tells the LLM that the first candidate is usually right but that it may pick something else.
After the LLM answers, Pig keeps only the migrated statement. It renames variables back and checks every new import path against the target library. When the path does not exist, Pig replaces it with the closest valid path, for example `from aiohttp import ClientSession`.
Pig's ranking alone puts the right target first in 124 of 257 source-target pairs and in the top 3 in 151 of 257 (48% and 59%, computed here).
Pig's evaluation is manual: several authors check that the migrated code means the same thing, and any disagreement counts as a failure.

**3.2 Pig's own failure analysis names exactly the case that breaks our gate.**
In the 44 tasks every model failed, 106 of 308 answers still used a wrong API. In one example the LLM ignored the correct candidate `verifier` and invented `set_verifier`, which does not exist [S2].
In 85 answers the right API was not among the candidates at all, because the two names look nothing alike: `add_argument` vs `option` (argparse to click), `encrypt` vs `hashpw`.
The authors say their name-and-type heuristic cannot capture APIs with different names or a different design, and they leave better candidate generation as future work.
Flask `abort` -> FastAPI `HTTPException` is this kind of pair.

**3.3 Islam et al. (ASE 2025) is the baseline every later Python paper compares against.**
The prompt is zero-shot: the whole file and the two library names, with "do not refactor" rules [S3].
GPT-4o got 94% of individual code changes right, but only 57% of migrations fully right [S3].
Accuracy drops on non-one-to-one mappings. For GPT-4o, one-to-one changes are 91% correct and one-to-many changes 80% [S3].
The most common errors are wrong argument handling, swapping in a different exception type, and edits nobody asked for.
The paper does not check automatically that the APIs the LLM uses exist in the target library. Correctness comes from manual comparison with the developer's change, plus tests on the 25 migrations that have covering tests.
MigrateLib [S4] wraps this study into a tool. It adds test runs and post-processing, but still has no explicit mapping step and no existence check.

**3.4 HaPiM shows that a separate mapping step in the prompt helps, but only for Java.**
HaPiM trains a small model that embeds APIs by how they are used and declared. The model infers cross-library mappings, and HaPiM puts those mappings into the LLM prompt [S6].
Pig notes that HaPiM was evaluated only on Java libraries and on Java to C#. Pig also notes there is no off-the-shelf API mapping tool for Python [S2].
HaPiM's model needs a large corpus of client code for each library, which we do not have for arbitrary candidates.

**3.5 The pre-LLM baselines all need data we do not have at gate time.**
SimilarAPI [S13] and KGE4AR [S15] embed APIs from usage code or documentation. Teyton [S14] and RAPIM [S16] mine migrations other projects already did.
All are Java-only, and all need either a usage corpus or past migrations for the specific library pair.
MigrationHelper [S17], SALM [S18] and LibRec [S10] work at the library level. They answer "which library", which our pipeline already does upstream. They do not answer "which API".

**3.6 Test-based verification is the norm for full migration, but it does not fit a gate.**
Spell [S7], MigrateLib [S4], MigMate [S5] and the Copilot study [S9] judge success by running tests.
The gate runs before any code is rewritten, so there is nothing to test yet.
The only check that works at gate time is the one Pig and DAG++ [S12] use: look the generated API up in the real API of the target library.

## 4. Verdict for our gate

**4.1 State of the art for our case: Pig's design, with the candidate step widened past name similarity.**
No published paper does exactly what our gate needs: Python, mapping only, every target checked against the real API surface.
Pig (FSE 2026) is the closest, and it is the strongest published Python result. It builds candidates from the installed target library's API set, which is the same triple our `ApiObject` stores (path, kind, parameter names). It lets the LLM choose the mapping. It repairs paths that do not exist.
Its weak point is the one that matters to us. Candidates come from name similarity, so pairs with different names (Flask `abort` -> FastAPI `HTTPException`) are missed. Pig reports this as its second largest failure group [S2].
HaPiM and the embedding baselines (SimilarAPI, KGE4AR) cover the different-name case better, but they are Java-only and need usage corpora [S2, S6, S13, S15].

**4.2 What this means for `propose_mapping` and `verify_mapping`.**
The gate already has Pig's check, and Pig's evidence says the check is necessary: LLMs invent APIs like `set_verifier` even when the correct one is in the prompt [S2].
A design that follows the literature:

```
for each source member (from CodeQL):
    shortlist = top-k surface entries by name + parameter similarity   # Pig's ranker, difflib + Hungarian
    ask the LLM for the target, giving it the member, the shortlist,
        and permission to name any other surface path or "no equivalent"
verify_mapping: keep a target only if it exists in the candidate's own surface   # already implemented
coverage = verified members / all members
```

Letting the LLM name a path outside the shortlist covers the different-name pairs that Pig's ranker misses. `verify_mapping` then removes any invented target.

**4.3 Known failure modes the gate must expect.**
- Invented APIs: an API that does not exist in the target library [S2]. `verify_mapping` removes these.
- A real API with the wrong meaning: Islam et al. report `get()` used where `post()` was needed [S3]. An existence check cannot catch this. It would inflate coverage. A kind check (a function should map to a callable) and a parameter-similarity floor would limit it. No paper reports this exact guard, so treat it as our own design.
- One-to-many and one-to-zero mappings: accuracy is lower here [S3]. Pig handles one-to-zero by deleting the call [S2]. For the gate, a "no equivalent" answer should count as not covered, and a one-to-many answer should count as covered when at least one target exists.
- Different module paths for the same API: Pig repairs these by choosing the closest valid path [S2]. Our `matches` compares the tail of the path, which already tolerates this.
- Non-function elements: 40% of library pairs involve decorators, attributes or exceptions [S1]. CodeQL member lists must include them, or coverage is measured on a subset.

**4.4 Caveat: "verified" means "exists", not "equivalent".**
Every paper that judges equivalence does it by manual review or by tests [S2, S3, S7]. An existence-checked mapping proves only that the candidate exposes the target API. That is enough for a coverage gate. It is not enough to claim the migration will work.

## 5. Sources

- [S1] Islam, Jha, Akhmetov, Nadi. Characterizing Python Library Migrations (PyMigTax, PyMigBench 2.0). FSE 2024. https://arxiv.org/html/2207.01124v2 . Original PyMigBench: MSR 2023 Data Showcase, https://conf.researchr.org/details/msr-2023/msr-2023-data-showcase/20/PyMigBench-A-Benchmark-for-Python-Library-Migration
- [S2] Kang, Oh, An, Oh. Pig: Leveraging Large Language Models for Python Library Migrations. PACMSE 3 (FSE 2026). https://doi.org/10.1145/3797072 . Preprint PDF: https://prl.korea.ac.kr/papers/fse26-pig.pdf . Artifact: https://github.com/kupl/pig_artifact (repository not opened; URL from the paper's data-availability section) and https://doi.org/10.5281/zenodo.19480524 . FSE page: https://conf.researchr.org/details/fse-2026/fse-2026-research-papers/116/Pig-Leveraging-Large-Language-Models-for-Python-Library-Migrations
- [S3] Islam, Jha, Mahmoud, Akhmetov, Nadi. An Empirical Study of Python Library Migration Using Large Language Models. ASE 2025. https://arxiv.org/abs/2504.13272 (HTML: https://arxiv.org/html/2504.13272v2). ASE page: https://conf.researchr.org/details/ase-2025/ase-2025-papers/30/An-Empirical-Study-of-Python-Library-Migration-Using-Large-Language-Models
- [S4] Islam, Jha, Mahmoud, Nadi. MigrateLib: a tool for end-to-end Python library migration. arXiv 2510.08810. https://arxiv.org/abs/2510.08810v3 . Code and data: https://doi.org/10.6084/m9.figshare.29602517 (not opened)
- [S5] Kebede, Mahmoud, Islam, Nadi. MigMate: A VS Code Extension for LLM-based Library Migration of Python Projects. IDE '26. https://arxiv.org/html/2603.01596v1
- [S6] Zhou, Wang, Xu, Yao, Pan, Xu, Ma. Hybrid API Migration: A Marriage of Small API Mapping Models and Large Language Models. Internetware 2023. https://doi.org/10.1145/3609437.3609466 (abstract read through the Semantic Scholar API; full text not reachable)
- [S7] Ramos, Gamboa, Lynce, Manquinho, Martins, Le Goues. Spell: Synthesis of Programmatic Edits using LLMs. arXiv 2602.01107. https://arxiv.org/html/2602.01107v1
- [S8] Almeida, Xavier, Valente. Automatic Library Migration Using Large Language Models: First Results. ESEM 2024. https://arxiv.org/abs/2408.16151v3 . DOI: https://doi.org/10.1145/3674805.3690746
- [S9] Almeida, Xavier, Valente. Using Copilot Agent Mode to Automate Library Migration: A Quantitative Assessment. arXiv 2510.26699. https://arxiv.org/html/2510.26699v2
- [S10] Han, Wang, Gu, et al. LibRec: Benchmarking Retrieval-Augmented LLMs for Library Migration Recommendations. arXiv 2508.09791. https://arxiv.org/html/2508.09791
- [S11] Wang, Qiu, Gu, Shen. ApiRAT: Integrating Multi-source API Knowledge for Enhanced Code Translation with LLMs. arXiv 2504.14852. https://arxiv.org/html/2504.14852
- [S12] Jain, Kwiatkowski, Ray, Ramanathan, Kumar. On Mitigating Code LLM Hallucinations with API Documentation. arXiv 2407.09726. https://arxiv.org/abs/2407.09726
- [S13] Chen, Xing, Liu, Ong. Mining Likely Analogical APIs across Third-Party Libraries via Large-Scale Unsupervised API Semantics Embedding. IEEE TSE, 2021, DOI 10.1109/TSE.2019.2896123. https://portal.fis.tum.de/en/publications/mining-likely-analogical-apis-across-third-party-libraries-via-la/ . Demo: https://2020.icse-conferences.org/details/Demonstrations/8/SimilarAPI-Mining-Analogical-APIs-for-Library-Migration
- [S14] Teyton, Falleri, Blanc. Automatic Discovery of Function Mappings between Similar Libraries. WCRE 2013. Slides: https://www.labri.fr/perso/falleri/img/slides/wcre13-2.pdf (paper itself not opened)
- [S15] Liu, Yang, Lou, Peng, Zhou, Du, Yang. Recommending Analogical APIs via Knowledge Graph Embedding. ESEC/FSE 2023. https://arxiv.org/abs/2308.11422v1
- [S16] Alrubaye, Mkaouer, Khokhlov, Reznik, Ouni, Mcgoff. Learning to Recommend Third-Party Library Migration Opportunities at the API Level. Applied Soft Computing 90, 2020. https://arxiv.org/pdf/1906.02882
- [S17] He, Xu, Ma, Xu, Liang, Zhou. A Multi-Metric Ranking Approach for Library Migration Recommendations. SANER 2021. Repository: https://github.com/hehao98/MigrationHelper . Related: He et al., A Large-Scale Empirical Study on Java Library Migrations, ESEC/FSE 2021, https://2021.esec-fse.org/details/fse-2021-papers/40/A-Large-Scale-Empirical-Study-on-Java-Library-Migrations-Prevalence-Trends-and-Rat (DOI https://dl.acm.org/doi/10.1145/3468264.3468571)
- [S18] Gu, He, Zhou. Self-Admitted Library Migrations in Java, JavaScript, and Python Packaging Ecosystems: A Comparative Study. SANER 2023. https://dblp1.uni-trier.de/rec/conf/wcre/GuHZ23.html

Not verified: HaPiM's numbers and LLM, Teyton's numbers, SimilarAPI's numbers, and the contents of the Pig and MigrateLib repositories.
