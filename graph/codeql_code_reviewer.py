"""The code reviewer: a CodeQL scan behind the orchestrator's ``run_code_reviewer``.

CodeQL lists every use of every changed package, the API-status annotator marks
each row removed / kept / unknown, and the manifest is merged onto the
blackboard. No model is involved, so a second call returns the same manifest and
``orchestrator_instructions`` cannot change what is found.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from graph.api_status import (
    AnnotationResult,
    InterpreterJudge,
    annotate_blackboard_manifest,
    interpreter_judge_for,
    status_fields,
)
from graph.blackboard_utils import merge_manifest
from graph.stdlib_scan import StdlibScanPlan, StdlibScanPlanner
from graph.test_companions import PyPIDependencyMetadata, TestCompanionFinder
from models import Blackboard, OccurrenceManifest, TestCompanion
from models.input_layer import MigrationSpec
from models.input_layer.sbom_diff import INTERPRETER_PACKAGE
from utils import log_agent_invoke_end, log_agent_invoke_error, log_agent_invoke_start
from utils.maven_scan_copy import ResolvingCodeQLAnalyzer
from utils.source_paths import is_protected, is_test_path
from utils.code_retrieval import (
    PrefixSelector,
    build_search_summary,
    dedupe_and_cap,
    import_name_for,
    load_code_retrieval_limits,
    occurrence_from_row,
)

logger = logging.getLogger(__name__)

CODEQL_REVIEWER_NAME = "codeql-code-reviewer"

def _packages_to_scan(spec: MigrationSpec) -> list[str]:
    if spec.migration_type == "substitution" and spec.source_libraries:
        return list(spec.source_libraries)
    return sorted(p for p in spec.sbom_diff.all_changed_packages if p != INTERPRETER_PACKAGE)


def _ecosystem_for(spec: MigrationSpec) -> Ecosystem:
    return MavenEcosystem() if spec.ecosystem == "maven" else PyPIEcosystem()


@dataclass(frozen=True)
class ScanTarget:
    """One CodeQL query: the import roots it covers and the package they stand for."""

    prefixes: tuple[str, ...]
    package: str

    @property
    def label(self) -> str:
        return "stdlib" if self.package == INTERPRETER_PACKAGE else self.prefixes[0]


def scan_targets(spec: MigrationSpec, stdlib_plan: StdlibScanPlan | None = None) -> list[ScanTarget]:
    """One target per CodeQL query.

    Explicit `scan_prefixes` are used as given: Maven package prefixes cannot be
    derived from coordinates, and a dotted Python entry (`OpenSSL.crypto`) is queried
    through its import root and narrowed per row by `PrefixSelector`. Otherwise each
    changed PyPI distribution maps to its import root; two distributions sharing a
    root are queried once. An interpreter upgrade adds one query over the stdlib
    modules the plan selected.
    """
    if spec.scan_prefixes:
        selector = PrefixSelector(spec.scan_prefixes, spec.ecosystem)
        return [ScanTarget((root,), root) for root in selector.query_roots]

    targets: list[ScanTarget] = []
    queried: dict[str, str] = {}
    for package in _packages_to_scan(spec):
        import_name = import_name_for(package)
        if import_name in queried:
            logger.info("Skipping %s: import root %r already queried for %s",
                        package, import_name, queried[import_name])
            continue
        queried[import_name] = package
        targets.append(ScanTarget((import_name,), package))
    if stdlib_plan and stdlib_plan.modules:
        targets.append(ScanTarget(stdlib_plan.modules, INTERPRETER_PACKAGE))
    return targets


def _in_scope(row: dict[str, str], spec: MigrationSpec, target_root: Path) -> bool:
    if not spec.scan_paths:
        return True
    try:
        relative = Path(row.get("filePath", "")).resolve().relative_to(target_root)
    except ValueError:
        return False
    return spec.covers(relative.as_posix())


def _codeql_output_dir() -> tuple[Path, bool]:
    """Working dir for the database and query artifacts, and whether we own it."""
    configured = os.getenv("CODEQL_OUTPUT_DIR")
    if configured:
        path = Path(configured)
        path.mkdir(parents=True, exist_ok=True)
        return path, False
    return Path(tempfile.mkdtemp(prefix="codeql_retrieval_")), True


def _build_database(analyzer: CodeQLAnalyzer, target_root: Path) -> str:
    try:
        return analyzer.create_database(target_root)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"CodeQL database creation failed for {target_root}: {exc.stderr}"
        ) from exc


def coverage_for(
    spec: MigrationSpec, failed_packages: list[str], stdlib_plan: StdlibScanPlan | None = None
) -> tuple[str, list[str]]:
    """Every scanned package is covered; a failed query is not, nor an interpreter
    upgrade whose stdlib could not be scanned (no interpreter surface to select
    the modules with). The orchestrator's rule then brings in web search and
    the baseline failures for it."""
    uncovered = sorted(set(failed_packages))
    interpreter_changed = INTERPRETER_PACKAGE in spec.sbom_diff.upgraded
    stdlib_scanned = stdlib_plan is not None and stdlib_plan.covered
    if interpreter_changed and not stdlib_scanned and INTERPRETER_PACKAGE not in uncovered:
        uncovered.append(INTERPRETER_PACKAGE)
    return ("partial" if uncovered else "complete"), uncovered


def scan_manifest(
    spec: MigrationSpec,
    output_dir: Path,
    stdlib_plan: StdlibScanPlan | None = None,
    interpreter_judge: InterpreterJudge | None = None,
    companions: list[TestCompanion] | None = None,
) -> OccurrenceManifest:
    """Run CodeQL for every scan target and fold the rows into a manifest.

    Stdlib rows are judged on the spot and only the `removed` ones kept:
    `os.path.join` is not a lead, `collections.Mapping` is. Each test companion
    is queried too, and only its uses inside test code are kept, as harness rows.
    """
    companions = companions or []
    target_root = Path(spec.target_repo_path).resolve()
    limits = load_code_retrieval_limits()
    plan = stdlib_plan or StdlibScanPlan()
    targets = scan_targets(spec, plan)
    if not targets:
        coverage, uncovered = coverage_for(spec, [], plan)
        return OccurrenceManifest(
            occurrences=[],
            search_summary=(
                f"CodeQL scan of {target_root} skipped: the SBOM diff lists no library to scan."
                + plan.note()
            ),
            empty=True,
            coverage=coverage,
            uncovered_packages=uncovered,
        )

    analyzer = ResolvingCodeQLAnalyzer(_ecosystem_for(spec), output_dir=output_dir, removed_libraries=spec.sbom_diff.removed)
    db_path = _build_database(analyzer, target_root)

    selector = PrefixSelector(spec.scan_prefixes, spec.ecosystem) if spec.scan_prefixes else None
    include_tests = spec.test_edit_policy == "harness_only"
    occurrences = []
    test_occurrences = []
    hits_per_package: dict[str, int] = {}
    failed_packages: list[str] = []
    file_cache: dict[Path, list[str] | None] = {}
    raw_rows = 0
    for target in targets:
        try:
            rows = analyzer.query(list(target.prefixes), db_path, label=target.label)
        except subprocess.CalledProcessError as exc:
            logger.warning("CodeQL query failed for %s (%s): %s", target.package, target.label, exc.stderr)
            failed_packages.append(target.package)
            continue
        raw_rows += len(rows)
        found = []
        for row in rows:
            package = selector.match(row, target.label) if selector else target.package
            if package is None:
                continue
            occurrence = occurrence_from_row(
                row, package_name=package, target_root=target_root, limits=limits,
                file_cache=file_cache, ecosystem=spec.ecosystem, include_tests=include_tests,
            )
            # The scope names production directories; test rows (harness_only) live outside it.
            if occurrence is not None and (
                _in_scope(row, spec, target_root) or _in_test_tree(occurrence.file_path, target_root, spec.ecosystem)
            ):
                found.append(occurrence)
        if target.package == INTERPRETER_PACKAGE and interpreter_judge is not None:
            found = _judged_stdlib_rows(found, interpreter_judge)
        production = 0
        for occurrence in found:
            if _in_test_tree(occurrence.file_path, target_root, spec.ecosystem):
                test_occurrences.append(occurrence)
            else:
                occurrences.append(occurrence)
                production += 1
        hits_per_package[target.package] = production

    for companion in companions:
        test_occurrences.extend(
            _companion_test_rows(analyzer, db_path, companion, spec, target_root, limits, file_cache)
        )

    kept, dropped = dedupe_and_cap(occurrences, limits)
    kept_in_tests, _ = dedupe_and_cap(test_occurrences, limits)
    summary = build_search_summary(
        target_root=target_root, hits_per_package=hits_per_package, raw_rows=raw_rows,
        kept=len(kept), files=len({o.file_path for o in kept}), dropped=raw_rows - len(kept),
        failed_packages=failed_packages,
    )
    coverage, uncovered = coverage_for(spec, failed_packages, plan)
    logger.info(
        "CodeQL retrieval complete: %d occurrences, %d dropped by dedupe/caps", len(kept), dropped
    )
    return OccurrenceManifest(
        occurrences=kept,
        test_occurrences=kept_in_tests,
        test_companions=companions,
        search_summary=summary + plan.note(),
        empty=not kept,
        coverage=coverage,
        uncovered_packages=uncovered,
    )


def _companion_test_rows(
    analyzer: CodeQLAnalyzer,
    db_path: str,
    companion: TestCompanion,
    spec: MigrationSpec,
    target_root: Path,
    limits,
    file_cache: dict,
) -> list:
    """A companion's uses in test code; a failed query leaves coverage untouched (it is guidance only).

    Left out: uses in protected test paths, and attribute accesses on a parameter (`getParameter` in the
    API path), whose type CodeQL does not know: a fixture's `monkeypatch.setattr` is not a pytest member.
    """
    try:
        rows = analyzer.query([companion.import_root], db_path, label=companion.import_root)
    except subprocess.CalledProcessError as exc:
        logger.warning("CodeQL query failed for test companion %s: %s", companion.distribution, exc.stderr)
        return []
    found = (
        occurrence_from_row(
            row, package_name=companion.distribution, target_root=target_root, limits=limits,
            file_cache=file_cache, ecosystem=spec.ecosystem, include_tests=True,
        )
        for row in rows
        if not _through_parameter(row.get("apiPath"))
    )
    return [
        o for o in found
        if o is not None
        and _in_test_tree(o.file_path, target_root, spec.ecosystem)
        and not is_protected(Path(o.file_path).relative_to(target_root).as_posix(), spec.protected_test_paths)
    ]


def _through_parameter(api_path: str | None) -> bool:
    return bool(api_path) and ("getParameter(" in api_path or "getKeywordParameter(" in api_path)


def build_companion_finder() -> TestCompanionFinder:
    return TestCompanionFinder(PyPIDependencyMetadata())


def _test_companions(board: Blackboard) -> list[TestCompanion]:
    """Found once per run (the first review); a rescan reuses them."""
    if board.spec.test_edit_policy != "harness_only":
        return []
    if board.manifest is not None:
        return board.manifest.test_companions
    installed = set(board.installed_distributions) if board.installed_distributions is not None else None
    return build_companion_finder().find(board.spec, installed)


def _in_test_tree(file_path: str, target_root: Path, ecosystem: str) -> bool:
    return is_test_path(Path(file_path).relative_to(target_root), ecosystem)


def _judged_stdlib_rows(rows: list, judge: InterpreterJudge) -> list:
    """Only the stdlib rows judged `removed`.

    `kept` rows are working code. `unknown` stdlib rows are paths through call
    results (`re.compile.findall`, `builtins.object.__init__.x`) that no
    interpreter can resolve as a name; they are noise, not leads, since every
    real stdlib name was probed on both interpreters.
    """
    judge.judge(rows)
    return [occurrence for occurrence in rows if occurrence.api_status == "removed"]


def plan_stdlib_scan(spec: MigrationSpec) -> tuple[StdlibScanPlan, InterpreterJudge | None]:
    """The stdlib modules to scan and the judge for their rows; fails soft to "not scanned"."""
    change = spec.sbom_diff.upgraded.get(INTERPRETER_PACKAGE)
    if change is None:
        return StdlibScanPlan(), None
    try:
        judge = interpreter_judge_for(spec)
        return StdlibScanPlanner(judge).plan(spec), judge
    except Exception as exc:  # the library scan must still run
        logger.warning("Stdlib scan planning failed; interpreter stays uncovered: %s", exc)
        return StdlibScanPlan(change=change, basis="unavailable"), None


def review_response(
    board: Blackboard, subagent: str, annotation: AnnotationResult | None
) -> dict[str, Any]:
    """The `run_code_reviewer` tool response, identical in shape for both reviewers."""
    manifest = board.manifest
    if manifest is None:
        raise ValueError("review_response requires a merged manifest")
    response = {
        "status": "ok",
        "subagent": subagent,
        "coverage": manifest.coverage,
        "occurrences": len(manifest.occurrences),
        "files": len(manifest.files_affected),
        "uncovered_packages": manifest.uncovered_packages,
        "search_summary": manifest.search_summary,
        **status_fields(annotation, str(Path(board.spec.target_repo_path).resolve())),
    }
    if board.spec.test_edit_policy == "harness_only":
        response["test_occurrences"] = len(manifest.test_occurrences)
        response["test_companions"] = [
            f"{c.distribution} (requires {', '.join(c.depends_on)})" for c in manifest.test_companions
        ]
    return response


def invoke_codeql_code_reviewer(board: Blackboard) -> dict[str, Any]:
    """Scan, annotate, merge onto the blackboard: the deterministic `run_code_reviewer`."""
    if shutil.which("codeql") is None:
        raise RuntimeError("codeql is not installed or not on PATH - cannot retrieve occurrences")
    spec = board.spec
    plan, judge = plan_stdlib_scan(spec)
    started_at = log_agent_invoke_start(
        CODEQL_REVIEWER_NAME,
        {
            "target_repo_path": str(spec.target_repo_path),
            "scan_targets": [(t.label, t.package, len(t.prefixes)) for t in scan_targets(spec, plan)],
            "stdlib_scan": plan.basis,
        },
    )
    companions = _test_companions(board)
    output_dir, owned = _codeql_output_dir()
    try:
        manifest = scan_manifest(spec, output_dir, plan, judge, companions)
    except Exception as exc:
        log_agent_invoke_error(CODEQL_REVIEWER_NAME, started_at, exc)
        raise
    finally:
        if owned:
            shutil.rmtree(output_dir, ignore_errors=True)

    merge_manifest(board, manifest)
    annotation = annotate_blackboard_manifest(board, judge)
    response = review_response(board, CODEQL_REVIEWER_NAME, annotation)
    log_agent_invoke_end(CODEQL_REVIEWER_NAME, started_at, response)
    return response


def rescan_after_apply(board: Blackboard) -> dict[str, Any]:
    """Scan the patched tree again and replace the manifest: what is still `removed`
    is the ground truth of remaining breakage, whatever the tests say."""
    response = invoke_codeql_code_reviewer(board)
    api_status = response.get("api_status") or {}
    # An empty manifest is not annotated, so it carries no counts: nothing left means 0.
    remaining = 0 if response["occurrences"] == 0 else api_status.get("removed")
    payload = {
        "status": "ok",
        "occurrences": response["occurrences"],
        "files": response["files"],
        "coverage": response["coverage"],
        "remaining_removed": remaining,
        "removed_members": response.get("removed_members", []),
    }
    if board.spec.test_edit_policy == "harness_only" and board.manifest is not None:
        payload["remaining_removed_in_tests"] = sum(
            1 for o in board.manifest.test_occurrences if o.api_status == "removed"
        )
        companions = {c.distribution for c in board.manifest.test_companions}
        payload["remaining_companion_uses"] = sum(
            1 for o in board.manifest.test_occurrences if o.package_name in companions
        )
    return payload
