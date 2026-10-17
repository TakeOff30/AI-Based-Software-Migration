# T1c — TPL search v3: a Java library with a public-facing flaw

Search date 2026-10-17. Goal: a third-party library (TPL) with a supply-chain attack or a critical,
public-facing flaw, a smaller and a bigger repository that use it, a substitute that candidate
retrieval actually proposes, and tests that run the call sites. Java/Maven first. Research only: no
pipeline, harness or candidate_retrieval code was changed. Outputs are next to this file in
`tpl_v3/`.

**Result in one paragraph.** fastjson 1.x (CVE-2026-16723, remote code execution under default
settings, July 2026) meets the library criteria, and retrieval proposes real substitutes for it
(Gson, Jackson). XStream (CVE-2021-39144, in CISA KEV) does too (Jackson XML, JAXB). The
repositories are the problem, as with litellm. Of ten fastjson repositories measured, only
ModelEngine-Group/app-platform has tests that run most call sites (62% by fastjson-free tests). No
smaller repository reaches 50%. The only XStream repository big enough, WxJava, does not run its
tests at all. No fastjson pair reaches the 80% target. Section 3 lists what is closest.

## 0. Maven Central blocked this machine (read before reusing any number)

From 2026-10-17 15:17 local, `repo1.maven.org` and `repo.maven.apache.org` answered every request
with `404` and `retry-after: 86361` (about 24 h). The trigger was the first retrieval run: CodeQL's
Java extraction (`--build-mode=none`) made about 609 requests for PowerJob's dependency jars, then
retrieval fetched jars and metadata for 73 candidates. The block covers Docker on this Mac too.

That first run reported "0 candidates": every jar download failed, so every substitute scored
coverage 0.00. It is kept as `data/candidate_retrieval/t1c/powerjob_fastjson.blocked.log` and is not
a result.

Every number below was produced through Google's mirror of Maven Central
(`https://maven-central.storage-download.googleapis.com/maven2/`), with no repository code changed:

- **CodeQL** (retrieval and harness): Apache Maven 3.9.9 on PATH, so CodeQL resolves dependencies
  with `mvn` instead of its own downloader, and a `settings.xml` that mirrors `central` to the
  Google copy. On the host it is found through `JAVA_TOOL_OPTIONS=-Duser.home=<dir>`, because CodeQL
  builds its Maven settings from Java's `user.home`, which ignores `$HOME` on macOS. Checked on
  didi/turbo: 0 fastjson rows while blocked, 58 with the mirror. In the harness container the
  Maven install and the same `settings.xml` were mounted (`JAVA_HOME` = CodeQL's bundled JDK).
- **candidate_retrieval**: `tpl_v3/run_retrieval.py`, a launcher outside the package, sets
  `api_surface.MAVEN_CENTRAL` and `registry.MAVEN_CENTRAL` to the mirror and runs
  `candidate_retrieval.main` with `runpy`. `search.maven.org` was not blocked.
- **Test runs**: `tpl_v3/coverage/settings.xml`, the same mirror for `central` only. Other
  repositories a pom declares stay as they are; hsweb needs one for a SNAPSHOT dependency.

## 1. TPL shortlist

Sources: GitHub advisory database (`gh api '/advisories?ecosystem=maven&severity=critical'
--paginate`: 958 advisories, 287 since 2024; severity high since 2024: 761; `type=malware`: 2, the
same two lookalike packages T1b found), OSV (`api.osv.dev/v1/query`), the CISA KEV feed (1,748
entries), Libraries.io dependents. A TPL was kept if it is a library (not an application) with
thousands of dependents and the flaw sits where outside input arrives.

| TPL | Advisory | Affected → fixed | Published | What an attacker can do | In KEV | Dependents (Libraries.io packages / repos) | Kept? |
|---|---|---|---|---|---|---|---|
| `com.alibaba:fastjson` | [CVE-2026-16723 / GHSA-crf3-v9rr-v7hj](https://github.com/advisories/GHSA-crf3-v9rr-v7hj) | 1.2.68–1.2.83 → 1.2.84 (released 2026-07-29; OSV still says `last_affected 1.2.83`, no fix) | 2026-07-23 | Remote code execution through `JSON.parse`, `JSON.parseObject(String)` and `parseObject(String, Class)`, with AutoType and SafeMode off and no gadget on the classpath. Only in an app run as a Spring Boot executable fat jar (`java -jar`). | no | 4,871 / 1,992 | **yes** |
| `com.alibaba:fastjson` (older) | [CVE-2025-70974 / GHSA-jm7w-5684-pvh8](https://github.com/advisories/GHSA-jm7w-5684-pvh8) | < 1.2.48 → 1.2.48 | 2026-01-09 | JNDI injection through `@type`; the advisory says it was exploited in the wild 2023–2025 | no | | context only |
| `com.thoughtworks.xstream:xstream` | [CVE-2021-39144 / GHSA-j9h8-phrw-h4fh](https://github.com/advisories/GHSA-j9h8-phrw-h4fh) and 13 more fixed in 1.4.18 | < 1.4.18 → 1.4.18 | 2021-08-25 | Remote command execution by manipulating the XML stream that `fromXML` reads | **yes** (added 2023-03-10) | 1,606 / 602 | **yes** |
| `org.asynchttpclient:async-http-client` | [CVE-2026-107282 / GHSA-jmqq-x5g9-9p2w](https://github.com/advisories/GHSA-jmqq-x5g9-9p2w) | 2.0.0–2.16.0 → 2.16.1; 3.0.0–3.0.12 → 3.0.13 | 2026-10-08 | On a replay to another host (failover filter or IOException retry) the first host's request and credentials go to the second host | no | 571 / 203 | no: 9 days old, no maintainer reactions yet; its 1k-star users are huge (Pulsar, Druid, Pinot) |
| `org.apache.logging.log4j:log4j-core` | [CVE-2021-44228 / GHSA-jfh8-c2jp-5v3q](https://github.com/advisories/GHSA-jfh8-c2jp-5v3q) | 2.0-beta9 … 2.14.1 → 2.15.0+ | 2021-12-10 | Remote code execution by logging an attacker string | yes | 12,837 / 3,347 | no: projects call `log4j-api`, the flaw is in `log4j-core`. Retrieval reads the artifact's own packages (`org.apache.logging.log4j.core`), which application code rarely calls, so R would be near empty |
| `org.thymeleaf:thymeleaf` | [CVE-2026-40478 / GHSA-xjw8-8c5c-9r79](https://github.com/advisories/GHSA-xjw8-8c5c-9r79) | ≤ 3.1.3 → 3.1.4 | 2026-04-15 | Template injection when user input reaches the engine | no | 571 / 308 | no: the code to migrate is HTML templates, not Java call sites |
| `com.fasterxml.jackson.core:jackson-databind` | [CVE-2026-54512 / GHSA-j3rv-43j4-c7qm](https://github.com/advisories/GHSA-j3rv-43j4-c7qm) (high) | 2.10.0–2.21.3 → 2.21.4 | 2026-06-23 | Polymorphic-typing allowlist bypass, only with default typing enabled | no | 30,531 / 11,296 | no: high, opt-in feature, and a fixed release exists |
| `org.yaml:snakeyaml` | [CVE-2022-1471 / GHSA-mjmj-j48q-9wg2](https://github.com/advisories/GHSA-mjmj-j48q-9wg2) (high) | ≤ 1.33 → 2.0 | 2022-12-12 | Code execution when untrusted YAML goes through `Constructor` | no | 4,347 / 1,918 | no: the natural substitute, `jackson-dataformat-yaml`, depends on SnakeYAML, and retrieval drops such substitutes (`79d9777`) |

Also read on the [fastjson2 wiki advisory](https://github.com/alibaba/fastjson2/wiki/Security-Advisory:-Remote-Code-Execution-in-fastjson-1.2.68%E2%80%931.2.83)
for CVE-2026-16723: it lists 1.2.84, SafeMode or the `1.2.83_noneautotype` build as fixes and
migration to fastjson2 as the long-term one. The 1.2.84 release date is from deps.dev's version list
for `com.alibaba:fastjson`. XStream 1.4.17's 18 OSV records were read from `api.osv.dev`.

### 1.1 Candidate retrieval (decides whether a TPL is usable)

Run on the host, one at a time, `recon-pipeline` at `426dd47` (the head of the local branch, also
on `origin/main`; `origin/recon-pipeline` is the older `8013cac`), CodeQL 2.27.0, DeepSeek v4 flash
through OpenRouter, `--mode record`, lookups live on 2026-10-17. Stores and logs:
`data/candidate_retrieval/t1c/` in the main checkout (git-ignored).

**fastjson 1.2.83 on PowerJob** (`23a9cce3`, 252 CodeQL rows over the whole repository; about 66
mapping calls, 2026-10-17 15:24–16:08). 73 candidates generated, 14 passed the gate. Full ranked list
in `tpl_v3/candidates_fastjson_powerjob.json` (a replay of the recorded run with `--top-k 100`),
dropped ones in `tpl_v3/dropped_powerjob_fastjson.txt`.

| Candidate | Kind / label | API coverage | Prior support | Added deps | Scorecard maintained / review / policy | Real substitute? |
|---|---|---|---|---|---|---|
| `org.jetbrains.kotlinx:kotlinx-serialization-json-jvm` 1.11.0 | COMPETITOR | 0.80 | 0 | 3 | 9 / 8 / 0 | usable from Java only awkwardly |
| `cn.hutool:hutool-all` 5.8.48 | COMPETITOR | 0.75 | 0 | 0 | 10 / 3 / 10 | a utility kitchen sink with its own `JSONUtil` |
| **`com.google.code.gson:gson` 2.14.0** | MODERN_REPLACEMENT | **0.70** | 4 | 1 | 10 / 9 / 10 | **yes** |
| `com.jsoniter:jsoniter` 0.9.23 | COMPETITOR | 0.70 | 0 | 0 | 0 / 3 / 0 | unmaintained |
| `org.codehaus.jackson:jackson-core-asl` 1.9.11 | MODERN_REPLACEMENT | 0.65 | 2 | 0 | – | Jackson 1, end of life |
| **`com.fasterxml.jackson.core:jackson-core` 2.22.3** | MODERN_REPLACEMENT | 0.50 | 9 | 0 | 10 / 0 / 10 | yes (with databind) |
| `org.codehaus.jackson:jackson-mapper-asl` 1.9.13 | MODERN_REPLACEMENT | 0.50 | 2 | 1 | – | no: warnings CVE-2019-10172, CVE-2019-10202 |
| `io.argonaut:argonaut_2.12` 6.3.10 | COMPETITOR | 0.50 | 0 | 2 | – | Scala |
| `org.springframework.boot:spring-boot-configuration-processor` 4.1.1 | COMPETITOR | 0.40 | 0 | 0 | 10 / 1 / 10 | no |
| `com.hazelcast:hazelcast` 5.7.0 | COMPETITOR | 0.40 | 0 | 0 | 10 / 0 / 10 | no |
| **`com.fasterxml.jackson.core:jackson-databind` 2.22.3** | MODERN_REPLACEMENT | 0.45 | **20** | 2 | 10 / 0 / 10 | **yes** |
| `com.alibaba.fastjson2:fastjson2-kotlin` 2.0.65 | COMPETITOR | 0.35 | 0 | 5 | 10 / 4 / 10 | Kotlin extension of fastjson2 |
| `org.jetbrains.kotlinx:kotlinx-serialization-core-jvm` 1.11.0 | COMPETITOR | 0.20 | 0 | 2 | 9 / 8 / 0 | no |
| `tools.jackson.module:jackson-module-kotlin` 3.2.3 | COMPETITOR | 0.25 | 0 | 8 | 10 / 0 / 10 | no |

Two findings about retrieval itself, reported here and not fixed:

- **No version candidate.** OSV records CVE-2026-16723 as `last_affected 1.2.83` with no fixed
  version, so `OsvVersionProvider` finds no clean release, although 1.2.84 exists. Retrieval offers
  only substitutes for fastjson.
- **fastjson2 was dropped by mistake.** Its reason is "depends on com.alibaba:fastjson itself".
  Pinning chose `2.0.65.android8`: Maven ordering ranks the unknown qualifier `android8` above the
  plain `2.0.65`. deps.dev lists `com.alibaba:fastjson 1.2.83` as a dependency of that Android build
  (the plain 2.0.65 pom has fastjson only in `test` scope). So the official successor never reached
  the API-coverage step.

**XStream 1.4.17 on WxJava** (`af212bd6`, 166 CodeQL rows; 52 mapping calls, 16:10–16:30). 30
candidates generated, 5 passed (`tpl_v3/candidates_xstream_wxjava.json`,
`tpl_v3/dropped_wxjava_xstream.txt`):

| Candidate | Kind / label | API coverage | Prior support | Added deps |
|---|---|---|---|---|
| `com.thoughtworks.xstream:xstream` 1.4.21 | VERSION_UPGRADE | 0.94 | – | 0 |
| `org.glassfish.jaxb:jaxb-runtime` 4.0.9 | COMPETITOR | 0.40 | 0 | 6 |
| **`com.fasterxml.jackson.dataformat:jackson-dataformat-xml` 2.22.3** | MODERN_REPLACEMENT | 0.45 | 5 | 5 |
| `de.ruedigermoeller:fst` 3.0.4-jdk17 | MODERN_REPLACEMENT | 0.32 | 3 | 81 |
| `com.sun.xml.bind:jaxb-impl` 4.0.9 | MODERN_REPLACEMENT | 0.28 | 7 | 8 |

Verdict: **both TPLs are usable for retrieval.** Async-http-client, Log4j, Thymeleaf, jackson-databind
and SnakeYAML were not run, for the reasons in the shortlist.

## 2. Candidate repositories

**How they were found.** Sourcegraph stream search over Java production files
(`/^import\s+(static\s+)?com\.alibaba\.fastjson\./`, test trees excluded): 3,023 repositories, 315
with 1k+ stars. Filtered with the GitHub API to a permissive licence, not archived, a commit since
2025-10-01: 102. Of those, 46 were cloned and their fastjson version read from every pom/Gradle file
at HEAD. Reactions were found with `git log -G fastjson` on build files since 2026-07-15.
TimeMachine-bench is a Python benchmark; none of these repositories is in it. XStream: the same
search gave 383 repositories, 55 with 1k+ stars, 26 after the filter.

**Base commit** = the parent of the first reaction commit. With no reaction, HEAD on 2026-10-17
(still on an affected release). **Size** = the harness count (`run --measure-only`, case-study image,
draft TOMLs in `tpl_v3/`). Every row was checked against `git ls-tree` of the base commit: no
untracked or case-duplicated files. **Coverage** = `tpl_v3/coverage/run_cov_maven.sh`, described in
§4: "fastjson-free" counts only passing test classes whose source does not mention
`com.alibaba.fastjson`; "any" counts all test classes.

Not affected by CVE-2026-16723 and therefore skipped: repositories on `1.2.83_noneautotype`
(alibaba/Sentinel, jetlinks-community, SeimiCrawler), on the 2.x compatibility line (JeecgBoot,
smart-admin, waynboot-mall, datavane/tis, unidbg at HEAD) or below 1.2.68 (hasor).

| Repo | Stars | Licence | Last commit | fastjson at base | Spring Boot fat jar? | Reachability (file:line) | Maintainer reaction | \|R\| (files) | Coverage fastjson-free / any | Build, test files | Offline |
|---|---|---|---|---|---|---|---|---|---|---|---|
| [didi/turbo](https://github.com/didi/turbo) | 1,218 | Apache-2.0 | 2026-03-20 | 1.2.83 | no (library; demo is) | `engine/.../util/FlowModelUtil.java:102` parses a deployed flow model | none | 17 (8) | **no tests run**: JUnit 4 classes under Spring Boot 3 without the vintage engine; they also expect MySQL at 127.0.0.1:3306 | Maven, Java 21, 37 | – |
| [opensolon/solon](https://github.com/opensolon/solon) (2 fastjson modules) | 2,796 | Apache-2.0 | 2026-10-16 | 1.2.83 | no (Solon, not Spring Boot) | `solon-serialization-fastjson/.../FastjsonEntityConverter.java` decodes HTTP request bodies | **1.2.84** (`94c62ff3c1`, 2026-08-03) | 30 (5) | **47% / 47%** (14 sites; the 5 `nami-coder-fastjson` sites have no tests; 5 of 12 classes fail at the base, e.g. a boolean serialized as `1`) | Maven, Java 8, 22 | yes |
| [zhp8341/flink-streaming-platform-web](https://github.com/zhp8341/flink-streaming-platform-web) | 1,857 | MIT | 2025-12-02 | 1.2.83 | yes | `flink-streaming-web-common/.../UserSession.java:34` parses the session JSON | none | 47 (7) | **0% / 0%** (13 of 14 test classes need MySQL) | Maven, Java 8, 19 | no |
| [alibaba/spring-ai-alibaba](https://github.com/alibaba/spring-ai-alibaba) | 11,030 | Apache-2.0 | 2026-10-07 | 1.2.83 | yes (admin server) | `starter-a2a-nacos/.../GraphAgentExecutor.java` handles A2A requests | **2.0.58 compat release** (`dc6fcadc`, 2026-07-31) | 50 (14) | **2% / 10%** of all 50 (root modules: 1 of 23 sites; the 27 sites in `spring-ai-alibaba-admin`, a separate Maven project, were not run) | Maven, Java 17, 213 | yes |
| [dromara/MaxKey](https://github.com/dromara/MaxKey) | 1,973 | Apache-2.0 | 2026-10-17 | 1.2.83 | yes | `maxkey-starter-social/.../AuthFeishu2Request.java:79` parses an OAuth provider response | **1.2.84** (`1871ca91`, 2026-08-20) | 61 (5) | not run (Gradle; 69 test files, none near these sites) | Gradle | ? |
| [hs-web/hsweb-framework](https://github.com/hs-web/hsweb-framework) | 8,394 | Apache-2.0 | 2026-10-15 | 1.2.83 | apps built on it are | `hsweb-authorization-api/.../SimpleAuthenticationBuilder.java:148` parses an authentication JSON | **`1.2.83_noneautotype`** (`c87b0a6f3`, 2026-07-22, one day after disclosure) | 68 (9) | **29% / 29%** (48 classes eligible; `SimpleAuthenticationBuilder`, `DictionaryItemEntity`, `EnumDict` untested) | Maven, Java 17, 101 | yes (depends on a SNAPSHOT from a separate repo) |
| [sermant-io/Sermant](https://github.com/sermant-io/Sermant) | 1,343 | Apache-2.0 | 2026-02-06 | 1.2.83 | backend yes; agent runs inside host apps | `sermant-backend/.../server/ServerHandler.java` parses agent messages from the network | none (last commit before disclosure) | 83 (29) | **29% / 29%** (backend module does not build offline: its frontend plugin downloads Node) | Maven, Java 8, 702 | partly |
| [vivo/MoonBox](https://github.com/vivo/MoonBox) | 1,344 | Apache-2.0 | 2026-05-29 | 1.2.83 | yes | – | none | 105 (45) | not run (6 test files) | Maven | ? |
| [PowerJob/PowerJob](https://github.com/PowerJob/PowerJob) | 7,798 | Apache-2.0 | 2026-10-01 | 1.2.83 | **yes** (`powerjob-server-starter/pom.xml:66`) | `powerjob-server-core/.../WorkflowInstanceManager.java:186` parses `initParams` from the OpenAPI | **1.2.84** (`632eddaf`, 2026-09-29) | 127 (30) | **17% / 24%** (server tests need a database; `PowerJobClient` 26 sites untested) | Maven, Java 8, 97 | partly |
| [ModelEngine-Group/app-platform](https://github.com/ModelEngine-Group/app-platform) | 1,456 | MIT | 2026-09-29 | 1.2.83 | **no** (FIT framework) | `waterflow-service/.../parsers/FlowGraphData.java:180` parses the flow graph users submit (`AippFlowController`) | none | 247 (52) | **62% / 74%** (only the two modules holding 227 sites were tested: 68% of those) | Maven, Java 17, 383 | yes |
| [binarywang/WxJava](https://github.com/binarywang/WxJava) (XStream) | 33,163 | Apache-2.0 | 2026-10-10 | XStream 1.4.17 | – (SDK) | parses WeChat callback XML | **1.4.18** (`159471c9`, 2021-08-25) | not counted (166 CodeQL rows incl. tests in retrieval) | **~0%**: the root pom sets surefire `<skip>true</skip>`; flipped in a scratch copy, 1 class runs (TestNG suites need WeChat credentials) | Maven, Java 8, 232 | – |
| apache/inlong | 1,507 | Apache-2.0 | 2026-09-16 | 1.2.83 | – | – | none | not counted: CodeQL ran over 40 min and was stopped | – | Maven | – |

Other XStream repositories screened and not measured: Netflix/eureka (12 files, old Gradle build with
JCenter, base `5e19beec`), theonedev/onedev (9 files, 40 test files, base `592e8126`),
OpenHFT/Chronicle-Map (9 files, its 2026 upgrade fixes only a DoS, no test files under
`src/test`), openhab-core/-addons (EPL-2.0).

## 3. Recommended pairs

None of these reaches the 80% oracle target. In order of how close they come:

**Pair A: solon (30, 5 files) + app-platform (247, 52 files), fastjson.** The best oracle available: app-platform's tests run 62% of its 247 sites without
touching fastjson (68% inside the two modules that hold 227 of them), and its build runs offline with
no failing test class. solon is the only smaller repository near 50% (47%), and it reacted to the
CVE with 1.2.84 on 2026-08-03. Ratio 8.2x, 5 vs 52 files. Bases: solon
`5de6c04d80f18cad9f6b9243f13ea39da5d11b80`, app-platform `33d52830981370671e152fea2ee63e4df7eba2ae`.
Weak points: app-platform never reacted, and neither repository runs as a Spring Boot fat jar, so
CVE-2026-16723's exploit condition does not hold for either. The parse calls are reachable, the
known exploit path is not. If app-platform were narrowed to `waterflow-service` and
`aipp-plugin` (227 sites, 41 files), the ratio would be 7.6x.

**Pair B: solon (30, 5 files) + PowerJob (127, 30 files), fastjson.** Both reacted to CVE-2026-16723
(solon 2026-08-03, PowerJob 2026-09-29, both with 1.2.84), ratio 4.2x, PowerJob is a Spring Boot fat
jar with a reachable parse of OpenAPI input. Bases: solon `5de6c04d80f18cad9f6b9243f13ea39da5d11b80`,
PowerJob `23a9cce319dbdaa49f1fa0f7c97daa511dcd4600`. The oracle is the weakest of the three: 47% and
17%. It would need HTTP-level tests like dspy's, and PowerJob's server tests a database in the image.

**Compared with the existing pairs:**

| Pair | Trigger | Sizes (ratio) | Coverage | Reachable from repo code |
|---|---|---|---|---|
| chemprop + anomalib | Lightning compromise, CVE-2026-58659 | 403 / 1116 (2.8x) | 73% / 76% | yes (`load_from_checkpoint`) |
| dspy + PraisonAI | litellm compromise; 17 proxy advisories | 29 / 88 (3.0x) | 100% / 89%, only with our HTTP-level tests | no (proxy not run) |
| A: solon (30, 5 files) + app-platform | fastjson CVE-2026-16723 (critical RCE) | 30 / 247 (8.2x) | 47% / 62% | parse reachable; fat-jar condition not met by either (neither is Spring Boot) |
| B: solon + PowerJob | fastjson CVE-2026-16723 | 30 / 127 (4.2x) | 47% / 17% | parse reachable; fat jar only in PowerJob |

Chemprop + anomalib remain the strongest oracle. fastjson brings what neither existing pair has: a
critical flaw in request parsing, no fixed release in OSV, so retrieval proposes substitutes only,
and two maintainer reactions within weeks. It costs a test-writing step on every repository.

## 4. How it was measured

- Retrieval: `python tpl_v3/run_retrieval.py maven <checkout> <groupId:artifactId> <version> --mode
  record --snapshot-id <id> --snapshot-dir data/candidate_retrieval/t1c --data-dir data/priors`, with
  `PYTHONPATH` = a checkout of `426dd47`, the env described in §0, and keys read one by one from the
  main checkout's `.env`.
- Size: the case-study image with the main repository's `.git`, the Maven install and
  `coverage/settings.xml` mounted, `python -m evaluation.case_study.run --study t1c-m-<id> --subject
  evaluation/case_study/notes/tpl_v3/<id>.draft.toml --measure-only`, one study id per subject.
- Coverage: `coverage/run_cov_maven.sh <checkout> <maven image> <out> <package prefix[:prefix]>
  'com\.alibaba\.fastjson' [-pl <modules>]`, official `maven:3.9.9-eclipse-temurin-{8,17,21}` images:
  1. network on: `mvn install -DskipTests`, then the tests once, to download test-time plugins;
  2. `--network none`, `mvn -o -fn test`, the JaCoCo 0.8.12 agent on every JVM through
     `JAVA_TOOL_OPTIONS` (many poms set their own surefire `argLine` and would drop it) → `all.exec`
     and the surefire reports;
  3. `--network none`, only the eligible classes (`coverage/eligible_tests.py`: no failure or error
     in step 2, source does not match the TPL regex) → `eligible.exec`;
  4. `jacococli report` over the project's own packages only (app-platform copies third-party jars
     into `target/classes`); `coverage/score_jacoco.py` counts a site as run when any line of it has a
     covered instruction. Scores and uncovered sites: `coverage/<id>_score.txt`,
     `coverage/<id>_uncovered.csv`. Unit tests: `test_score_jacoco.py`, `test_eligible_tests.py`.
  Granularity is the test class, not the test method: a class with one failing test is not eligible.
  Modules without call sites were left out with `-pl` (PowerJob's worker tests idle for minutes).

## Not verified

- Coverage of MaxKey (Gradle), MoonBox and inlong; inlong's size.
- app-platform's sites outside `waterflow-service` and `aipp-plugin` (20 sites): their modules'
  tests were not run.
- Whether FIT apps are exposed to CVE-2026-16723: the advisory names Spring Boot fat jars only.
- WxJava's harness size: the count was stopped once its tests turned out not to run.
- The Maven Central block: assumed to expire about 2026-10-18 15:20; not rechecked.
