"""Scores of one run, computed from saved files only.

`R` is the set of (file, line) that reference the outgoing library on the
untouched tree, from CodeQL. `A` is the set of source lines the agent's diff
touched. Every metric here is set algebra on those two, plus the test verdicts
and a second CodeQL pass on the migrated tree (residual references). No LLM,
no network: the same files always give the same numbers.

Success (decision of 2026-10-17): every oracle test passes, and no test that
passed on the untouched environment fails, among the test files that do not
reference the outgoing library. The full suite is a secondary column. A subject
without an oracle falls back to the full suite.
"""

from __future__ import annotations

import io
import re
from collections import Counter, defaultdict
from pathlib import Path, PurePath
from typing import Any, Iterable, Literal, Mapping, Sequence

from pydantic import BaseModel, Field
from unidiff import PatchSet

from evaluation.metrics import _extract_edits
from graph.test_feedback import SUITE_SECTION_START
from models.testing import TestEditRecord
from utils.source_paths import is_production_source_file, is_test_path

from .oracle import OracleScore

Site = tuple[str, int]


class UsageRow(BaseModel):
    """One CodeQL hit, with a repo-relative path."""

    file: str
    line_start: int
    line_end: int
    member: str
    #: The line names the outgoing library; False for a use CodeQL reached through data flow.
    direct: bool = True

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
#: Lines of an optional-import guard (`try:` / `except ImportError:` / `x = None`); they go with the import.
_IMPORT_GUARD_LINE: dict[str, re.Pattern[str]] = {
    "pypi": re.compile(
        r"^\s*(try:|else:|pass|except\s*\(?\s*(ImportError|ModuleNotFoundError)\b[^:]*:|\w+\s*=\s*None)\s*(#.*)?$"
    ),
    "maven": re.compile(r"(?!)"),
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
    is an import or part of an optional-import guard, and at least one is an import.
    """
    pattern, guard = _IMPORT_LINE[ecosystem], _IMPORT_GUARD_LINE[ecosystem]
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
                if any(pattern.match(l.value) for l in group) and all(
                    pattern.match(l.value) or guard.match(l.value.rstrip("\n")) or not l.value.strip() for l in group
                ):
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
    text = raw_output or ""
    if SUITE_SECTION_START in text:
        text = text.rsplit(SUITE_SECTION_START, 1)[1]
    tail = text[-32_000:]
    if ecosystem == "maven":
        matches = _SUREFIRE.findall(tail)
        if not matches:
            return TestCounts()
        run, failures, errors, skipped = (int(x or 0) for x in matches[-1])
        # Skipped tests did not run, as pytest counts them; errors may be build failures, which are no test.
        total, failed = run - skipped, failures + errors
        return TestCounts(total=total, passed=max(total - failed, 0), failed=failed)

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
    manifest_recall: float | None, succeeded: bool, residual_refs: int, *, high: float = 0.8, single_agent: bool = False
) -> Attribution:
    """§4.4 of the study plan: which stage a run's outcome points at.

    A single agent (Gemini CLI) has no manifest stage, so its failures are the migrator's.
    """
    if single_agent:
        return "migrator" if not succeeded else "incomplete_weak_suite" if residual_refs > 0 else "none"
    if manifest_recall is None:
        return "no_reference"
    shown = manifest_recall >= high
    if not succeeded:
        return "migrator" if shown else "manifest"
    if residual_refs > 0:
        return "incomplete_weak_suite"
    return "none" if shown else "suite_misses_sites"


def test_edit_summary(test_edits: Sequence[TestEditRecord], restored: Sequence[TestEditRecord]) -> dict[str, Any]:
    """Verdict counts and one line per verdict (no diffs) for outcome.json and run.json, both arms."""
    verdicts = Counter(record.verdict for record in test_edits)
    return {
        "accepted": verdicts["accepted"],
        "rejected": verdicts["rejected"],
        "forbidden": verdicts["forbidden"],
        "restored_by_harness": len(restored),
        "edited_files": len({r.file_path for r in test_edits if r.verdict == "accepted"}),
        "by_reason": dict(Counter(reason for r in [*test_edits, *restored] for reason in r.reasons)),
        "verdicts": [
            {"wave": r.wave, "file_path": r.file_path, "verdict": r.verdict, "reasons": r.reasons,
             "by_harness_after_run": r in restored}
            for r in [*test_edits, *restored]
        ],
    }


class LibraryPatch(BaseModel):
    """One write onto the target library's namespace in production code: a quality flag, never a verdict."""

    file: str
    line: int
    #: The dotted name written (`any_llm.completion`), the `sys.modules` key, or the Java class put in
    #: the library's package (`com.google.gson.internal.Foo`).
    target: str
    kind: Literal["attribute", "setattr", "sys_modules", "package"]


class RunScores(BaseModel):
    r_size: int
    #: Sites whose line names the outgoing library; call-site recall is over these.
    r_direct: int
    #: Sites CodeQL reached through returned values (`.choices`, `.data`): a covariate.
    r_flow: int
    files_in_r: int
    api_breadth: int
    #: Distinct sites (file, first line) the migrator was shown; None for a single agent.
    manifest_size: int | None
    manifest_recall: float | None
    call_site_recall: float | None
    flow_site_recall: float | None
    file_recall: float | None
    edited_sites: int
    missed_sites: list[Site]
    off_target_edits: list[Site]
    residual_refs: int
    residual_rows: list[UsageRow]
    #: The oracle: passed / expected node ids, and whether every one passed with exactly those collected.
    oracle_passed: int | None
    oracle_total: int | None
    oracle_pass: bool | None
    oracle_collected_exactly: bool | None
    oracle_not_passed: list[str]
    #: Tests that passed on the untouched environment outside the library-touching files and fail now.
    regressions: list[str] | None
    regression_set_size: int | None
    success: bool | None
    success_basis: Literal["oracle_and_regressions", "full_suite"]
    #: Secondary: the whole suite on the migrated tree.
    full_suite_pass: bool
    baseline_tests: TestCounts
    final_tests: TestCounts
    test_count_non_decreasing: bool
    #: No use of the outgoing library is left (substitution), or no upgraded package at its old version.
    outgoing_removed: bool
    #: Success, the outgoing library gone, and the target library left unpatched.
    landed: bool
    attribution: Attribution
    test_edits: dict[str, Any]
    #: Writes onto the target library's module that production code added; success does not read them, landed does.
    target_library_patches: list[LibraryPatch] = Field(default_factory=list)
    target_library_patched: bool = False


def score_run(
    *,
    ecosystem: str,
    migration_type: str,
    required_rows: list[UsageRow],
    residual_rows: list[UsageRow],
    manifest_rows: list[Mapping[str, object]],
    diff_text: str,
    full_suite_pass: bool,
    baseline_output: str,
    final_output: str,
    twin_versions: Mapping[str, str] | None,
    upgraded: Mapping[str, tuple[str, str]],
    reference_tests: int | None = None,
    oracle: OracleScore | None = None,
    regressions: list[str] | None = None,
    regression_set_size: int | None = None,
    test_edits: Sequence[TestEditRecord] = (),
    restored: Sequence[TestEditRecord] = (),
    harness: str = "pipeline",
    target_library_patches: Sequence[LibraryPatch] = (),
) -> RunScores:
    """Scores of one run. `reference_tests` is the suite size on the untouched environment;
    in the target environment the baseline may break at import and count no tests.
    `oracle` is None for a subject without one; `regressions` is None when no reference run exists."""
    required = required_sites(required_rows)
    direct = required_sites(row for row in required_rows if row.direct)
    flow = {site: span for site, span in required.items() if site not in direct}
    required_lines = set().union(*required.values()) if required else set()
    agent = agent_edit_set(diff_text, ecosystem)
    single_agent = harness != "pipeline"
    shown = manifest_sites(manifest_rows)
    baseline = parse_test_counts(baseline_output, ecosystem)
    final = parse_test_counts(final_output, ecosystem)
    non_decreasing = final.total >= max(baseline.total, reference_tests or 0)
    residual = len(required_sites(residual_rows))
    # For a version bump the library stays in use, so hits on the migrated tree are
    # exposure, not leftovers; only a substitution reads them as incompleteness.
    leftovers = residual if migration_type == "substitution" else 0
    if migration_type == "substitution":
        removed = not residual_rows
    else:
        removed = version_bump_complete(twin_versions or {}, upgraded)
    if oracle is None:
        success: bool | None = full_suite_pass and non_decreasing
        basis = "full_suite"
    else:
        success = False if not oracle.all_passed else None if regressions is None else not regressions
        basis = "oracle_and_regressions"
    manifest_recall = None if single_agent else recall(sites_touched(required, shown), set(required))
    edited_direct = sites_touched(direct, agent)
    return RunScores(
        r_size=len(required),
        r_direct=len(direct),
        r_flow=len(flow),
        files_in_r=len({f for f, _ in required}),
        api_breadth=len({row.member for row in required_rows}),
        manifest_size=None if single_agent else len({(str(r["file"]), int(r["line_start"])) for r in manifest_rows}),  # type: ignore[arg-type]
        manifest_recall=manifest_recall,
        call_site_recall=recall(edited_direct, set(direct)),
        flow_site_recall=recall(sites_touched(flow, agent), set(flow)),
        file_recall=file_recall(agent, set(required)),
        edited_sites=len(agent),
        missed_sites=missed_sites(edited_direct, set(direct)),
        off_target_edits=off_target_edits(diff_text, required_lines, ecosystem),
        residual_refs=residual,
        residual_rows=residual_rows,
        oracle_passed=None if oracle is None else oracle.passed,
        oracle_total=None if oracle is None else oracle.expected,
        oracle_pass=None if oracle is None else oracle.all_passed,
        oracle_collected_exactly=None if oracle is None else oracle.collected_exactly,
        oracle_not_passed=[] if oracle is None else oracle.not_passed,
        regressions=regressions,
        regression_set_size=regression_set_size,
        success=success,
        success_basis=basis,  # type: ignore[arg-type]
        full_suite_pass=full_suite_pass,
        baseline_tests=baseline,
        final_tests=final,
        test_count_non_decreasing=non_decreasing,
        outgoing_removed=removed,
        landed=bool(success) and removed and not target_library_patches,
        attribution=attribute_failure(manifest_recall, bool(success), leftovers, single_agent=single_agent),
        test_edits=test_edit_summary(test_edits, restored),
        target_library_patches=list(target_library_patches),
        target_library_patched=bool(target_library_patches),
    )
