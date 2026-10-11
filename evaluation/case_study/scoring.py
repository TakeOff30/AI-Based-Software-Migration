"""Scores of one run, computed from saved files only.

`R` is the set of (file, line) that reference the outgoing library on the
untouched tree, from CodeQL. `A` is the set of source lines the agent's diff
touched. Every metric here is set algebra on those two, plus the test verdict
and a second CodeQL pass on the migrated tree (residual references). No LLM,
no network: the same files always give the same numbers.
"""

from __future__ import annotations

import io
import re
from collections import defaultdict
from pathlib import Path, PurePath
from typing import Iterable, Literal, Mapping

from pydantic import BaseModel
from unidiff import PatchSet

from evaluation.metrics import _extract_edits
from utils.source_paths import is_production_source_file, is_test_path

Site = tuple[str, int]


class UsageRow(BaseModel):
    """One CodeQL hit, with a repo-relative path."""

    file: str
    line_start: int
    line_end: int
    member: str

    @property
    def site(self) -> Site:
        return (self.file, self.line_start)

    def span(self) -> set[Site]:
        return {(self.file, line) for line in range(self.line_start, self.line_end + 1)}


_MANIFEST_FILES: dict[str, tuple[str, ...]] = {
    "pypi": ("setup.py", "setup.cfg", "pyproject.toml", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock"),
    "maven": ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle"),
}
_IMPORT_LINE: dict[str, re.Pattern[str]] = {
    "pypi": re.compile(r"^\s*(import\s+\S|from\s+\S+\s+import\s)"),
    "maven": re.compile(r"^\s*import\s+(static\s+)?[\w.]+(\.\*)?\s*;"),
}


def is_manifest_file(path: str, ecosystem: str) -> bool:
    name = PurePath(path).name
    return name in _MANIFEST_FILES[ecosystem] or (ecosystem == "pypi" and name.startswith("requirements"))


# --- building R, A and the manifest set --------------------------------------


def rows_from_codeql(
    rows: Iterable[Mapping[str, str]], repo_root: Path, ecosystem: str
) -> list[UsageRow]:
    """CodeQL CSV rows -> repo-relative usage rows on production source files only."""
    root = repo_root.resolve()
    usage: list[UsageRow] = []
    for row in rows:
        raw = row.get("filePath")
        if not raw:
            continue
        try:
            relative = Path(raw).resolve().relative_to(root)
        except ValueError:
            continue
        if not is_production_source_file(relative, ecosystem):
            continue
        try:
            start = int(row["startLine"])
            end = max(start, int(row["endLine"]))
        except (KeyError, TypeError, ValueError):
            continue
        usage.append(UsageRow(file=relative.as_posix(), line_start=start, line_end=end, member=str(row.get("memberName") or "")))
    return sorted(usage, key=lambda r: (r.file, r.line_start, r.member))


def required_sites(rows: Iterable[UsageRow]) -> dict[Site, set[Site]]:
    """R: one site per use of the outgoing library, keyed by where the use starts.

    A use that spans lines (a decorator with arguments, a wrapped call) is one site,
    not one per line. Rows that start on the same line (CodeQL reports one per API
    node of a statement) collapse into one site whose span is the union of theirs.
    """
    sites: dict[Site, set[Site]] = {}
    for row in rows:
        sites.setdefault(row.site, set()).update(row.span())
    return sites


def sites_touched(required: Mapping[Site, set[Site]], lines: set[Site]) -> set[Site]:
    """Sites with at least one of `lines` inside their span."""
    return {site for site, span in required.items() if span & lines}


def agent_edit_set(diff_text: str, ecosystem: str) -> set[Site]:
    """Source lines the agent edited, excluding the test tree."""
    return {
        (file, line)
        for file, lines in _extract_edits(diff_text).items()
        if not is_test_path(file, ecosystem)
        for line in lines
    }


def manifest_sites(occurrences: Iterable[Mapping[str, object]]) -> set[Site]:
    """Sites the migrator was shown, from repo-relative manifest rows."""
    sites: set[Site] = set()
    for occurrence in occurrences:
        start = int(occurrence["line_start"])  # type: ignore[arg-type]
        end = max(start, int(occurrence.get("line_end", start)))  # type: ignore[arg-type]
        sites |= {(str(occurrence["file"]), line) for line in range(start, end + 1)}
    return sites


# --- set metrics ---------------------------------------------------------------


def recall(hit: set[Site], reference: set[Site]) -> float | None:
    """|hit ∩ reference| / |reference|; None when there is nothing to recall."""
    if not reference:
        return None
    return len(hit & reference) / len(reference)


def file_recall(hit: set[Site], reference: set[Site]) -> float | None:
    files_hit = {f for f, _ in hit}
    files_ref = {f for f, _ in reference}
    if not files_ref:
        return None
    return len(files_hit & files_ref) / len(files_ref)


def missed_sites(edited: set[Site], required: set[Site]) -> list[Site]:
    return sorted(required - edited)


def _import_only_sites(diff_text: str, ecosystem: str) -> set[Site]:
    """Edited source lines whose whole change group is import statements.

    Walks hunks the way `_extract_edits` does: a run of `-`/`+` lines is one
    change group; each removed line is a site, a pure insertion is one site at
    the insertion point. The group is import-only when every changed line in it
    matches the ecosystem's import pattern.
    """
    pattern = _IMPORT_LINE[ecosystem]
    sites: set[Site] = set()
    try:
        patch = PatchSet(io.StringIO(diff_text))
    except Exception:
        return sites
    for patched_file in patch:
        source = patched_file.source_file if patched_file.source_file != "/dev/null" else patched_file.target_file
        file = re.sub(r"^[ab]/", "", source)
        for hunk in patched_file:
            current = hunk.source_start
            group: list = []

            def flush() -> None:
                nonlocal current
                if not group:
                    return
                removed = [l for l in group if l.is_removed]
                group_sites = {(file, current + i) for i in range(len(removed))} if removed else {(file, current)}
                if all(pattern.match(l.value) for l in group):
                    sites.update(group_sites)
                current += len(removed)
                group.clear()

            for line in hunk:
                if line.is_added or line.is_removed:
                    group.append(line)
                    continue
                flush()
                current += 1
            flush()
    return sites


def off_target_edits(diff_text: str, required: set[Site], ecosystem: str) -> list[Site]:
    """Edited source lines outside every span of R that are neither imports nor manifests.

    A diagnostic for scope creep, not a penalty: correct edits legitimately fall
    outside R (exception handling reshaped around a new API, for instance).
    """
    agent = agent_edit_set(diff_text, ecosystem)
    import_lines = _import_only_sites(diff_text, ecosystem)
    return sorted(
        site for site in agent - required
        if not is_manifest_file(site[0], ecosystem) and site not in import_lines
    )


# --- test counts and completeness -------------------------------------------------

# pytest's summary, its last line with outcome counts, lists them in any order: "1 failed, 594 passed, ...".
_PYTEST_OUTCOME = re.compile(r"(\d+)\s+(passed|failed|errors?)\b", re.IGNORECASE)
_UNITTEST_RAN = re.compile(r"Ran\s+(\d+)\s+tests?", re.IGNORECASE)
_SUREFIRE = re.compile(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)(?:,\s*Skipped:\s*(\d+))?")


class TestCounts(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0


def parse_test_counts(raw_output: str, ecosystem: str) -> TestCounts:
    """Best-effort counts from pytest/unittest (pypi) or Surefire (maven) output.

    Surefire prints one line per test class and a final summary after `Results:`;
    the last match is that summary, which is what MigrationBench's invariance
    check compares.
    """
    tail = (raw_output or "")[-32_000:]
    if ecosystem == "maven":
        matches = _SUREFIRE.findall(tail)
        if not matches:
            return TestCounts()
        total, failures, errors, _skipped = (int(x or 0) for x in matches[-1])
        failed = failures + errors
        return TestCounts(total=total, passed=total - failed, failed=failed)

    final_lines = [line for line in tail.splitlines() if _PYTEST_OUTCOME.search(line)]
    if final_lines:
        counts = {"passed": 0, "failed": 0}
        for number, outcome in _PYTEST_OUTCOME.findall(final_lines[-1]):
            counts["passed" if outcome.lower() == "passed" else "failed"] += int(number)
        return TestCounts(total=counts["passed"] + counts["failed"], **counts)
    ran = _UNITTEST_RAN.search(tail)
    if ran:
        total = int(ran.group(1))
        ok = re.search(r"^OK\b", tail[-800:], re.MULTILINE) is not None
        return TestCounts(total=total, passed=total if ok else 0, failed=0 if ok else total)
    return TestCounts()


def version_bump_complete(twin_versions: Mapping[str, str], upgraded: Mapping[str, tuple[str, str]]) -> bool:
    """No upgraded package is still present in the twin at its old version.

    A package the twin SBOM does not list at all is *unknown*, not incomplete: an
    unpinned requirement resolves inside the test image, which a tree scan cannot see.
    """
    return not any(
        twin_versions.get(package) == from_version for package, (from_version, _to) in upgraded.items()
    )


Attribution = Literal["none", "manifest", "migrator", "incomplete_weak_suite", "suite_misses_sites", "no_reference"]


def attribute_failure(
    manifest_recall: float | None, tests_pass: bool, residual_refs: int, *, high: float = 0.8
) -> Attribution:
    """§4.4 of the study plan: which stage a run's outcome points at."""
    if manifest_recall is None:
        return "no_reference"
    shown = manifest_recall >= high
    if not tests_pass:
        return "migrator" if shown else "manifest"
    if residual_refs > 0:
        return "incomplete_weak_suite"
    return "none" if shown else "suite_misses_sites"


class RunScores(BaseModel):
    r_size: int
    files_in_r: int
    api_breadth: int
    manifest_size: int
    manifest_recall: float | None
    call_site_recall: float | None
    file_recall: float | None
    edited_sites: int
    missed_sites: list[Site]
    off_target_edits: list[Site]
    residual_refs: int
    residual_rows: list[UsageRow]
    tests_pass: bool
    baseline_tests: TestCounts
    final_tests: TestCounts
    test_count_non_decreasing: bool
    migration_complete: bool
    landed: bool
    attribution: Attribution


def score_run(
    *,
    ecosystem: str,
    migration_type: str,
    required_rows: list[UsageRow],
    residual_rows: list[UsageRow],
    manifest_rows: list[Mapping[str, object]],
    diff_text: str,
    tests_pass: bool,
    baseline_output: str,
    final_output: str,
    twin_versions: Mapping[str, str] | None,
    upgraded: Mapping[str, tuple[str, str]],
    reference_tests: int | None = None,
) -> RunScores:
    """Scores of one run. `reference_tests` is the suite size on the untouched environment;
    in the target environment the baseline may break at import and count no tests."""
    required = required_sites(required_rows)
    required_lines = set().union(*required.values()) if required else set()
    agent = agent_edit_set(diff_text, ecosystem)
    shown = manifest_sites(manifest_rows)
    edited = sites_touched(required, agent)
    baseline = parse_test_counts(baseline_output, ecosystem)
    final = parse_test_counts(final_output, ecosystem)
    non_decreasing = final.total >= max(baseline.total, reference_tests or 0)
    residual = len(required_sites(residual_rows))
    # For a version bump the library stays in use, so hits on the migrated tree are
    # exposure, not leftovers; only a substitution reads them as incompleteness.
    leftovers = residual if migration_type == "substitution" else 0
    if migration_type == "substitution":
        complete = not residual_rows
    else:
        complete = version_bump_complete(twin_versions or {}, upgraded)
    manifest_recall = recall(sites_touched(required, shown), set(required))
    return RunScores(
        r_size=len(required),
        files_in_r=len({f for f, _ in required}),
        api_breadth=len({row.member for row in required_rows}),
        manifest_size=len(shown),
        manifest_recall=manifest_recall,
        call_site_recall=recall(edited, set(required)),
        file_recall=file_recall(agent, set(required)),
        edited_sites=len(agent),
        missed_sites=missed_sites(edited, set(required)),
        off_target_edits=off_target_edits(diff_text, required_lines, ecosystem),
        residual_refs=residual,
        residual_rows=residual_rows,
        tests_pass=tests_pass,
        baseline_tests=baseline,
        final_tests=final,
        test_count_non_decreasing=non_decreasing,
        migration_complete=complete,
        landed=tests_pass and complete and non_decreasing,
        attribution=attribute_failure(manifest_recall, tests_pass, leftovers),
    )
