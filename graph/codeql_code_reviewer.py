"""Deterministic code reviewer: a CodeQL scan in place of the code-reviewer agent.

Selected with ``CODE_RETRIEVER=codeql``. The orchestrator calls the same
``run_code_reviewer`` tool; instead of a ReAct agent reading files, CodeQL lists
every use of every changed package, the API-status annotator marks each row
removed / kept / unknown, and the manifest is merged onto the blackboard exactly
as the agent's would be. No model is involved, so a second call returns the same
manifest and ``orchestrator_instructions`` cannot change what is found.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from graph.api_status import AnnotationResult, annotate_blackboard_manifest, status_fields
from graph.blackboard_utils import merge_manifest
from models import Blackboard, OccurrenceManifest
from models.input_layer import MigrationSpec
from utils import log_agent_invoke_end, log_agent_invoke_error, log_agent_invoke_start
from utils.code_retrieval import (
    build_search_summary,
    dedupe_and_cap,
    import_name_for,
    load_code_retrieval_limits,
    occurrence_from_row,
)

logger = logging.getLogger(__name__)

CODEQL_REVIEWER_NAME = "codeql-code-reviewer"

#: `evaluation.sbom_adapter` anchors interpreter-only migrations on this pseudo-package.
INTERPRETER_PACKAGE = "python"


def _packages_to_scan(spec: MigrationSpec) -> list[str]:
    if spec.migration_type == "substitution" and spec.source_library:
        return [spec.source_library]
    return sorted(p for p in spec.sbom_diff.all_changed_packages if p != INTERPRETER_PACKAGE)


def _ecosystem_for(spec: MigrationSpec) -> Ecosystem:
    return MavenEcosystem() if spec.ecosystem == "maven" else PyPIEcosystem()


def scan_targets(spec: MigrationSpec) -> list[tuple[str, str]]:
    """(code prefix, package it stands for), one per CodeQL query.

    Explicit `scan_prefixes` are used verbatim: Maven package prefixes cannot be
    derived from coordinates. Otherwise each changed PyPI distribution maps to its
    import root; two distributions sharing a root are queried once.
    """
    if spec.scan_prefixes:
        return [(prefix, prefix) for prefix in spec.scan_prefixes]

    targets: list[tuple[str, str]] = []
    queried: dict[str, str] = {}
    for package in _packages_to_scan(spec):
        import_name = import_name_for(package)
        if import_name in queried:
            logger.info("Skipping %s: import root %r already queried for %s",
                        package, import_name, queried[import_name])
            continue
        queried[import_name] = package
        targets.append((import_name, package))
    return targets


def _interpreter_note(spec: MigrationSpec) -> str:
    change = spec.sbom_diff.upgraded.get(INTERPRETER_PACKAGE)
    if change is None:
        return ""
    return (
        f" Interpreter upgrade {change.from_version} -> {change.to_version}: stdlib breakage "
        "is not a library scan; work from the baseline failures."
    )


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


def coverage_for(spec: MigrationSpec, failed_packages: list[str]) -> tuple[str, list[str]]:
    """Every scanned package is covered; a failed query or the interpreter itself is not.

    CodeQL cannot scan the standard library, so an interpreter upgrade stays
    `uncovered`: the orchestrator's existing rule then brings in web search and
    the baseline failures for it.
    """
    uncovered = sorted(set(failed_packages))
    if INTERPRETER_PACKAGE in spec.sbom_diff.upgraded:
        uncovered.append(INTERPRETER_PACKAGE)
    return ("partial" if uncovered else "complete"), uncovered


def scan_manifest(spec: MigrationSpec, output_dir: Path) -> OccurrenceManifest:
    """Run CodeQL for every scan target and fold the rows into a manifest."""
    target_root = Path(spec.target_repo_path).resolve()
    limits = load_code_retrieval_limits()
    targets = scan_targets(spec)
    if not targets:
        coverage, uncovered = coverage_for(spec, [])
        return OccurrenceManifest(
            occurrences=[],
            search_summary=(
                f"CodeQL scan of {target_root} skipped: the SBOM diff lists no library to scan."
                + _interpreter_note(spec)
            ),
            empty=True,
            coverage=coverage,
            uncovered_packages=uncovered,
        )

    analyzer = CodeQLAnalyzer(_ecosystem_for(spec), output_dir=output_dir)
    db_path = _build_database(analyzer, target_root)

    occurrences = []
    hits_per_package: dict[str, int] = {}
    failed_packages: list[str] = []
    file_cache: dict[Path, list[str] | None] = {}
    raw_rows = 0
    for prefix, package in targets:
        try:
            rows = analyzer.query([prefix], db_path, label=prefix)
        except subprocess.CalledProcessError as exc:
            logger.warning("CodeQL query failed for %s (%s): %s", package, prefix, exc.stderr)
            failed_packages.append(package)
            continue
        raw_rows += len(rows)
        found = [
            occurrence
            for occurrence in (
                occurrence_from_row(
                    row, package_name=package, target_root=target_root, limits=limits,
                    file_cache=file_cache, ecosystem=spec.ecosystem,
                )
                for row in rows
            )
            if occurrence is not None
        ]
        hits_per_package[package] = len(found)
        occurrences.extend(found)

    kept, dropped = dedupe_and_cap(occurrences, limits)
    summary = build_search_summary(
        target_root=target_root, hits_per_package=hits_per_package, raw_rows=raw_rows,
        kept=len(kept), files=len({o.file_path for o in kept}), dropped=raw_rows - len(kept),
        failed_packages=failed_packages,
    )
    coverage, uncovered = coverage_for(spec, failed_packages)
    logger.info(
        "CodeQL retrieval complete: %d occurrences, %d dropped by dedupe/caps", len(kept), dropped
    )
    return OccurrenceManifest(
        occurrences=kept,
        search_summary=summary + _interpreter_note(spec),
        empty=not kept,
        coverage=coverage,
        uncovered_packages=uncovered,
    )


def review_response(
    board: Blackboard, subagent: str, annotation: AnnotationResult | None
) -> dict[str, Any]:
    """The `run_code_reviewer` tool response, identical in shape for both reviewers."""
    manifest = board.manifest
    if manifest is None:
        raise ValueError("review_response requires a merged manifest")
    return {
        "status": "ok",
        "subagent": subagent,
        "coverage": manifest.coverage,
        "occurrences": len(manifest.occurrences),
        "files": len(manifest.files_affected),
        "uncovered_packages": manifest.uncovered_packages,
        "search_summary": manifest.search_summary,
        **status_fields(annotation, str(Path(board.spec.target_repo_path).resolve())),
    }


def invoke_codeql_code_reviewer(board: Blackboard) -> dict[str, Any]:
    """Scan, annotate, merge onto the blackboard: the deterministic `run_code_reviewer`."""
    if shutil.which("codeql") is None:
        raise RuntimeError("codeql is not installed or not on PATH - cannot retrieve occurrences")
    spec = board.spec
    started_at = log_agent_invoke_start(
        CODEQL_REVIEWER_NAME,
        {"target_repo_path": str(spec.target_repo_path), "scan_targets": scan_targets(spec)},
    )
    output_dir, owned = _codeql_output_dir()
    try:
        manifest = scan_manifest(spec, output_dir)
    except Exception as exc:
        log_agent_invoke_error(CODEQL_REVIEWER_NAME, started_at, exc)
        raise
    finally:
        if owned:
            shutil.rmtree(output_dir, ignore_errors=True)

    merge_manifest(board, manifest)
    annotation = annotate_blackboard_manifest(board)
    response = review_response(board, CODEQL_REVIEWER_NAME, annotation)
    log_agent_invoke_end(CODEQL_REVIEWER_NAME, started_at, response)
    return response
