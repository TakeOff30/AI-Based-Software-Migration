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

## 5. apache/dolphinscheduler: a famous project with a real fastjson → Jackson migration (added 2026-10-17)

**Why this one.** The search in §2 only looked at repositories that still import fastjson today, so
the well-known projects that migrated years ago never appeared. GitHub commit search on Apache and
Alibaba projects finds several real, human migrations off fastjson (DolphinScheduler 2020, Nacos
2020, SeaTunnel 2022, ShenYu 2022, StreamPark 2022, ShardingSphere 2019, RocketMQ to fastjson2 2025).
DolphinScheduler was inspected first.

**The project.** [apache/dolphinscheduler](https://github.com/apache/dolphinscheduler): a workflow
scheduler (web UI + API server + master/worker servers), Apache-2.0, 14,527 stars, not archived, last
push 2026-10-16. Java 8, Maven, 1.2.1-SNAPSHOT at the base.

**The developers' migration** (on `dev`, read in a clone):

| PR | Commit | Merged | What it changed |
|---|---|---|---|
| [#2850](https://github.com/apache/dolphinscheduler/pull/2850) "Using Jackson instead of Fastjson" | `8f8ddae03` | 2020-05-31 | `JSONUtils` rewritten on Jackson, fastjson deprecated; 8 production + 7 test files |
| [#2960](https://github.com/apache/dolphinscheduler/pull/2960) "Using Jackson instead of Fastjson" | `11c4c5832` (merge) | 2020-06-13 | the rest: 97 production + 44 test files + 9 poms/licence files; fastjson annotations replaced, the Maven dependency and licence removed |

After #2850, 24 production files still imported fastjson; after #2960, none. The issue tracker shows
the security motive before the work: #1431 (2019-12-10, "high risk 0day vulnerability of fastjson"),
#2216 (2020-03-17, "fastjson should be replaced by Jaskson").

**Base commit** `c8ab27acb0cd6d0b4e251a2d4cf7e4a7aa33ae89` (2020-05-31), the parent of #2850.
fastjson **1.2.61** (`pom.xml:72`).

**Advisory.** [CVE-2022-25845 / GHSA-pv7h-hx5h-mgfj](https://github.com/advisories/GHSA-pv7h-hx5h-mgfj),
high, CVSS 8.1, published 2022-06-11: fastjson 1.2.25–1.2.82 can deserialize untrusted data by
bypassing the default AutoType restriction; fixed in 1.2.83. 1.2.61 is in range. (CVE-2026-16723
starts at 1.2.68 and does not apply.)

**Reachable from the project's own code over HTTP:**
- `DataSourceController.java:100` takes `@RequestParam("other") String other`;
  `DataSourceService.java:529` runs `JSON.parseObject(other, new TypeReference<LinkedHashMap<...>>)`.
- Process definitions submitted to the API: `ProcessDefinitionService.java:132`
  `JSONUtils.parseObject(processDefinitionJson, ProcessData.class)` → `JSONUtils.java:87`
  `JSON.parseObject(json, clazz)`.

**Call sites** (harness count, `tpl_v3/dolphinscheduler.draft.toml`, every row on a tracked file):
**|R| = 193 in 26 files**, 480 production files, tier medium. Where they are:

| Sites | File |
|---|---|
| 53 | `dolphinscheduler-server/.../task/datax/DataxTask.java` |
| 27 | `dolphinscheduler-api/.../service/ProcessDefinitionService.java` |
| 23 | `dolphinscheduler-api/.../dto/.../DependentParam.java` |
| 18 | `dolphinscheduler-api/.../service/DataSourceService.java` |
| 9 | `dolphinscheduler-server/.../task/sql/SqlTask.java` |
| 8 | `DataSourceParam.java`, `JSONUtils.java` (common) |
| 6 | `HttpTask.java`, `HadoopUtils.java` |
| 1–5 | 17 more files in alert, api, common, dao, remote, server, service |

Most used members: `JSONObject.put` 54, `JSON.parseObject` 38, `JSON.toJSONString` 20,
`JSONObject.getString` 20, `new JSONObject()` 18, `JSON.parseArray` 10. The developers' diff is
larger than R (105 production files): it also changed `@JSONField` annotations, imports and declared
types, which are not calls. 193 is 6.7x dspy's 29.

**Candidate retrieval on DolphinScheduler:** `426dd47`, same setup as §1.1, 2026-10-17, snapshot `t1c-dolphinscheduler-2`
(`tpl_v3/candidates_fastjson_dolphinscheduler.json`, `tpl_v3/dropped_dolphinscheduler_fastjson.txt`).
CodeQL rows over the whole repository: 257. The checkout's `mvnw` was deleted in a scratch copy
first: its wrapper jar is not in git, CodeQL prefers `./mvnw` over `mvn`, fails, and falls back to
the blocked downloader (that first run found 0 rows and is kept as
`dolphinscheduler_fastjson.mvnw-0rows.log`). 73 candidates, 14 passed, top 10:
`com.jsoniter:jsoniter` 0.94, `cn.hutool:hutool-all` 0.82, `kotlinx-serialization-json-jvm` 0.82,
**`gson` 2.14.0 0.76** (prior 4), `jackson-mapper-asl` 1.9.13 0.76 (Jackson 1), `jackson-core` 0.59,
**`jackson-databind` 2.22.3 0.53** (prior 20; the developers' choice), `argonaut` 0.53,
`vertx-core` 0.53, `spring-boot-configuration-processor` 0.41. No version candidate (same OSV gap as
§1.1), and fastjson2 dropped for the same `android8` pinning reason.

**Offline coverage:** not finished, and low so far. Offline (`--network none`), Java 8, modules alert, api,
common, remote, server, service:
- The DAO tests need PostgreSQL on `localhost:5432` (`dolphinscheduler-dao/src/main/resources/datasource.properties`);
  without it every mapper test errors after a connection timeout.
- The API module's Spring tests retry ZooKeeper on `localhost:2181` without end; the run was stopped there.
- From the modules that finished (common, alert, remote, service, server; 81 test classes, 75
  passing): **19 of 193 sites run (10%) by any test**. The big files are untested by them:
  `DataxTask` 53 sites, `SqlTask` 9, `HttpTask` 6. The API files (`ProcessDefinitionService` 27,
  `DependentParam` 23, `DataSourceService` 18) were not measured because their tests never finished.
Upstream CI starts PostgreSQL and ZooKeeper as services; the number with them is not known yet.

### 5.1 What setting it up as a subject takes

Ordered by what blocks what. Items 1–3 decide whether the subject is usable at all.

1. **Test services.** Build the subject image from `maven:3.9.9-eclipse-temurin-8`, add PostgreSQL and
   ZooKeeper 3.4, load DolphinScheduler's own schema (`sql/dolphinscheduler-postgre.sql`) at build
   time, and start both in the test script before `mvn`. The harness runs tests in one container,
   so they must live in the image, not as sidecars. Then rerun the coverage with them.
2. **Oracle.** If coverage stays far below 80% (likely: `DataxTask`, `SqlTask`, `HttpTask` build their
   JSON in code no test runs), write behaviour tests one layer up, as for dspy: feed `DataxTask`,
   `SqlTask`, `HttpTask` and the `DataSourceService`/`ProcessDefinitionService` parse paths fixed JSON
   in, assert on the JSON or parameters out. They must not import fastjson, so they survive the migration.
3. **Offline build.** Pre-fetch every dependency into the image (`mvn install -DskipTests`, then one
   test run) so the harness can run `mvn -o` with `--network none`. While Maven Central blocks this
   host, the image needs `tpl_v3/coverage/settings.xml` (Google mirror for `central`).
4. **Test command.** A `run_tests.sh` that runs `mvn -B -o -fn test -pl dolphinscheduler-common,dolphinscheduler-api` (§5.2) and prints
   one summed `Tests run: N, Failures: F, Errors: E, Skipped: S` line last. The harness reads only
   the last Surefire summary (`scoring.py:216`), which in a multi-module build is the last module's.
   Record `reference_tests`; deselect only environment failures (e.g. `MailUtilsTest`, which waits
   6 minutes on an SMTP server), each with a one-line reason.
5. **Dependency change** (`setup.patch`): the developers' pom edits from #2960 (drop fastjson from the
   6 poms and the licence list, add Jackson), applied the same way as dspy's.
6. **SBOM.** `sbom_command` output goes through `write_pip_sbom` (`security.py:148`), which writes
   `pkg:pypi` ids. A Maven subject needs a Maven variant (e.g. from `mvn dependency:list`) or Trivy on
   the tree. This is a harness change for T4, not done here.
7. **Subject file.** `subjects/dolphinscheduler.toml` from the draft: `ecosystem = "maven"`,
   `outgoing = ["com.alibaba.fastjson"]`, scope = common + api (§5.2), `target_cve = "CVE-2022-25845"`,
   `test_edit_policy = "harness_only"` (16 test files import fastjson; #2960 edited 44),
   `real_migration_commit` = `8f8ddae03` and `11c4c5832`.
8. **Target.** Candidate retrieval (above); the user picks. The developers picked Jackson.
9. **Pipeline on Java.** The pipeline has never run a Maven subject end to end. A smoke run (S1
   pipeline, S2 Gemini CLI, like T2's) on this subject comes before any measured run.

### 5.2 Narrowed scope: common + api (added 2026-10-17, user's choice)

A full test run of the seven modules is too slow to repeat inside every pipeline round, so the scope
was narrowed to the two modules that hold the HTTP-reachable parses and the `JSONUtils` wrapper.

**Size** (harness count, `tpl_v3/dolphinscheduler.draft.toml` with
`scope = ["dolphinscheduler-common","dolphinscheduler-api"]`): **|R| = 98 in 10 files**, 3.4x dspy.
`ProcessDefinitionService` 27, `DependentParam` 23, `DataSourceService` 18, `JSONUtils` 8,
`DataSourceParam` 8, `HadoopUtils` 6, `ProcessInstanceService` 4, `ResourcesService` 2,
`ParameterUtils` 1, `TaskNode` 1. The whole-repository count is kept as
`dolphinscheduler.fullrepo.R_pre.csv` / `.measured.json`.

**Test services.** The API's Spring tests need ZooKeeper on `localhost:2181` and PostgreSQL on
`localhost:5432` with DolphinScheduler's schema. For the measurement they ran as two containers on a
Docker network created with `--internal` (no route out): `postgres:11` with `sql/dolphinscheduler-postgre.sql`
loaded at start (37 tables) and `zookeeper:3.5.10` (3.4.14 has no arm64 image; the project's 3.4
client works with it), sharing one network namespace; the Maven container joined it with
`--network container:<postgres>` (`OFFLINE_NET` in `run_cov_maven.sh`). A subject image would install
both and start them in `run_tests.sh`, because the harness runs tests in one container.

**Time.** The scoped suite runs offline in **3 min 55 s** (common 3:35, api 0:20): 73 test classes,
340 tests, 3 failures in 2 classes. Three common tests account for over 3 minutes of sleeping
(`ThreadUtilsTest` 110 s, `RetryerUtilsTest` 45 s, `ThreadPoolExecutorsTest` 40 s) and run no
call site; deselecting them would bring a round to about 1 minute (not measured).

**Coverage** (`coverage/dolphinscheduler_score.txt`, uncovered sites in
`coverage/dolphinscheduler_uncovered.csv`):

| Tests counted | Sites run (of 98) |
|---|---|
| passing classes that do not import fastjson (66) | **11 (11%)** |
| all classes | **52 (53%)** |
| no test at all | 46: `DataSourceService` 18 (all, including the reachable parse at line 529), `ProcessDefinitionService` 13, `HadoopUtils` 5, `DependentParam` 5, `DataSourceParam` 2, 3 others |

The gap between 11% and 53% is seven test classes that import fastjson: `ProcessDefinitionServiceTest`,
`DependentParamTest`, `DataSourceParamTest`, `ResourcesControllerTest` (api) and `JSONUtilsTest`,
`ParameterUtilsTest`, `HttpUtilsTest` (common). Most hold results in `JSONObject`/`JSONArray`
variables and assert on them. The developers rewrote all seven in #2850/#2960. Under the
harness-only test-edit rule the migration may change their setup but not their assertions, so they
cannot judge it unchanged.

**What reaching 80% takes** (both before any measured run, and frozen like dspy's oracle):
1. Rewrite the seven classes' fastjson usage so they assert on strings, maps or the project's own
   types instead of `JSONObject` (same assertions, no fastjson import): about 41 more sites, 53%.
2. New tests for `DataSourceService` (18 sites: build, update and check-connection parameters,
   including `other` parsing at line 529) and the 13 untested `ProcessDefinitionService` sites
   (export/import of process definitions): up to about 85%.

### 5.3 Oracle tests: 98 of 98 call sites (added 2026-10-17)

**What was added** (`tpl_v3/dolphinscheduler/oracle_tests.patch`, `git apply -p0` on `c8ab27acb`, like
dspy's): 32 tests in 5 new classes under `org.apache.dolphinscheduler.oracle`, plus one line in the root
`pom.xml`. DolphinScheduler's surefire configuration lists every test class it runs (155 `<include>`
lines), so the patch adds `**/oracle/*OracleTest.java`. None of the classes imports fastjson.

| Class | Module | Tests | What it judges |
|---|---|---|---|
| `JsonUtilsOracleTest` | common | 13 | `JSONUtils` parse/serialize/map/list helpers, `ParameterUtils.curingGlobalParams`, `TaskNode.getTaskTimeoutParameter` |
| `HadoopUtilsOracleTest` | common | 3 | YARN application state and active ResourceManager read from JSON answers (`HttpUtils.get` stubbed with PowerMock) |
| `DataSourceServiceOracleTest` | api | 8 | `buildParameter` (incl. `other` parsing at line 529), `checkConnection` for all 8 database types, `updateDataSource` password handling, password masking in the paged list |
| `ProcessDefinitionServiceOracleTest` | api | 6 | export (data source and dependency names), batch export file, import (data source, dependency and sub-process ids resolved in the target project, schedule), tree view of a sub-process task |
| `InstanceAndResourceOracleTest` | api | 2 | `viewVariables` (global and local params), `authorizedFile` tree |

How they stay library-neutral:
- Results the project types with fastjson (`JSONUtils.parseObject(String)` returns `JSONObject`; the
  developers changed it to Jackson's `ObjectNode`) are held as `Object` and compared as JSON text,
  parsed with Jackson, which `common` already depends on. JSON is compared by structure, not by
  text, so key order and null handling do not matter.
- The tests enter only through methods that still exist after the developers' migration.
  `JSONUtils.toJson`, which they removed, is reached through `DataSourceService`'s list query.
- `DataSourceService` opens JDBC connections. The test deregisters the real drivers and registers a
  driver that accepts every `jdbc:` URL and records URL, user and password. So the connection a
  parameter string produces is checked without a database. Real drivers come back after the class.
- `TaskNodeParamFactory` is a static registry. The test registers handlers built on its mocks and
  restores the previous ones after each test.
- Only Mockito/PowerMock, no Spring context: the 32 tests need neither PostgreSQL nor ZooKeeper.

**Result on the base** (`coverage/dolphinscheduler_score.txt`; the before-numbers are kept as
`dolphinscheduler_before_oracle_*`):

| Run | Tests | Time | Sites run by passing fastjson-free tests |
|---|---|---|---|
| the 32 oracle tests alone, offline, no services | 32 passed | about 30 s incl. Maven | **98 / 98 (100%)** |
| scoped suite + oracle, offline, PostgreSQL + ZooKeeper | 372, 3 failures (the same 3 as before, in `common`) | 4 min 11 s | **98 / 98 (100%)**; 71 eligible classes |

**Check against the developers' migration** (`tpl_v3/dolphinscheduler/oracle_on_developer_migration.txt`):
the 5 classes copied into `11c4c5832` (no fastjson anywhere) compile, and 29 of 32 pass. The
3 failures are behaviour changes in that migration, not test artefacts:

1. `DependentParam.addExportSpecialParam`/`addImportSpecialParam` read `taskNode.path("dependence").asText()`.
   In a process definition `dependence` is a JSON object, and Jackson's `asText()` on an object is
   `""`. So export no longer adds project/definition names and import no longer maps their ids
   (fastjson's `getString` returned the object's JSON text). This pattern stayed until the refactor
   in #5832 (2021-07-29). Two tests fail on it (export NPE, import `expected 2 but was 999`).
2. `JSONUtils.toMap(String)` with Jackson cannot put the `localParams` array into a
   `Map<String,String>`, returns null, and `ProcessInstanceService.viewVariables` throws a
   NullPointerException for any task with local params. Whether upstream fixed this later was not
   checked.

The developers did ship a Jackson fix four days later (#2922, 2020-06-17, a different
serialization bug in `TaskNode`). So the oracle passes the base, fails where the human migration
changed behaviour, and runs in seconds without services. For the case study that means: a pipeline
run that reproduces these two mistakes fails the judge, which is the intended reading.

**Not done:** a break-the-site (mutation) check like dspy's; a rerun on the developers' tree after
the last test edit (the `@After` that restores the static registry; no assertion changed);
`ResourcesService` lines 1131–1132 only build log messages, so the test executes them but cannot judge
their output.

### 5.4 Subject files (added 2026-10-17)

`subjects/dolphinscheduler.toml` and `subjects/dolphinscheduler/` (details in the harness README).
Changes against §5.2/§5.3:

- **Scope widened to six modules** (common, api, alert, dao, remote, service): `api` is built on the
  other four, and the developers' dependency change removes fastjson from them too, so they stop
  compiling without a migration. |R| = 113 in 16 files (harness count on the untouched tree).
- **Oracle extended to 113 of 113.** Two more classes in `api`: `DependencyModulesOracleTest`
  (dao's `ProcessDefinition` global params, `ProcessService` command dedup and sub-process lookup,
  the remote command body and `LogClientService` reading a response, alert HTML and DingTalk JSON,
  and two helpers nothing in this build calls any more, checked only while they exist) and
  `EnterpriseWeChatTokenOracleTest` (token read from a local HTTP server on 127.0.0.1; PowerMock would
  hide the class from JaCoCo). 42 tests, all pass on the base; on the developers' migration 39 of 42
  pass, the same 3 failures as in §5.3.
- **Checks run:** untouched environment (base + oracle patch) 373 tests, 0 failures, as root and as
  a non-root user; target environment (both patches) fails to compile, exit 1; `--measure-only` on
  the subject file; the pipeline's baseline step replayed with the harness's own checkout, image build
  and test command (fails as expected). A full harness repetition was started and stopped after 56
  Gemini calls: the profile forces a 500-call budget, and a stale unpatched checkout of the draft
  (same id at the time) made its baseline pass; the draft's id is now `dolphinscheduler_draft`.
