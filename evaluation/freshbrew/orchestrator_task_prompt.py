"""FreshBrew evaluation task instructions for the orchestrator initial user message."""

from __future__ import annotations


def build_freshbrew_orchestrator_task_prompt(
    target_jdk: int | str,
    *,
    source_jdk: int | str = 8,
) -> str:
    """Return the initial user-task brief for FreshBrew JDK migration runs."""
    target = str(target_jdk)
    source = str(source_jdk)
    return f"""# FreshBrew JDK migration task

Migrate this Java project from JDK {source} to JDK {target}. Success means a passing `mvn verify`.

## Objectives
1. Resolve compilation and build-lifecycle errors from deprecated/removed APIs, stricter access controls, or outdated build plugins.
2. Fix runtime failures and breaking test assertions from behavioral changes between JDK {source} and {target}.
3. Update build configuration (`pom.xml` or `build.gradle`): upgrade plugins, add dependencies for libraries removed from the JDK (e.g. JAXB), or bump library versions to JDK {target}-compatible releases.

## Execution rules
- Fix code and build files incrementally; address errors in logical clusters (e.g. build plugins before source compilation).
- Prefer build configuration changes when a compilation error can be fixed by updating a dependency or compiler plugin.
- Retain original business logic; do not modernize to Java {target} features (records, text blocks) unless required to fix a breaking change.
- Prefer backward-compatible fixes within JDK {target} compliance.

## Test output
When `run_fixer` reports `tests.total_tests: 0` with `tests.passed: false`, treat that as a **build failure** (compile/POM/setup), not “no tests to run”. Fix build configuration and compilation before addressing test logic.

## Code reviewer steering (JDK / Maven)
The SBOM upgrade for `java-runtime` is a synthetic JDK migration signal — not a literal package or import to grep for.

On `run_code_reviewer`, pass `orchestrator_instructions` that direct the reviewer to:
- Read or search `pom.xml` first.
- Use `grep_pattern` with `file_extensions` like `["xml", "java", "properties"]`.
- Prioritize Maven/JDK build configuration: `java.version`, `maven-compiler-plugin`,
  `source`, `target`, `release`, annotation processors such as Lombok, Maven plugins,
  and dependency/plugin errors from `baseline_test_run`.
- Avoid walking Java package directories one level at a time looking for a `java-runtime`
  symbol. Once build config and baseline-error locations are covered, expect a complete
  manifest grounded in those files/snippets.
"""
