import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from models import OccurrenceManifest
from models.input_layer import MigrationSpec
from models.pipeline_state import PipelineState
from utils import (
    log_agent_invoke_end,
    log_agent_invoke_error,
    log_agent_invoke_start,
)
from utils.code_retrieval import (
    build_search_summary,
    dedupe_and_cap,
    import_name_for,
    load_code_retrieval_limits,
    occurrence_from_row,
)

logger = logging.getLogger(__name__)

_NODE_NAME = "code_retriever_codeql"


#: `evaluation.sbom_adapter` anchors interpreter-only migrations on this pseudo-package.
INTERPRETER_PACKAGE = "python"


def _packages_to_scan(spec: MigrationSpec) -> list[str]:
    if spec.migration_type == "substitution" and spec.source_library:
        return [spec.source_library]
    return sorted(p for p in spec.sbom_diff.all_changed_packages if p != INTERPRETER_PACKAGE)


def _ecosystem_for(spec: MigrationSpec) -> Ecosystem:
    return MavenEcosystem() if spec.ecosystem == "maven" else PyPIEcosystem()


def _scan_targets(spec: MigrationSpec) -> list[tuple[str, str]]:
    """(code prefix, package it stands for), one per CodeQL query.

    Explicit `scan_prefixes` are used verbatim: Maven package prefixes cannot be
    derived from coordinates, and a case study names them in its subject file.
    Otherwise each changed PyPI distribution maps to its import root; two
    distributions sharing a root are queried once.
    """
    if spec.scan_prefixes:
        return [(prefix, prefix) for prefix in spec.scan_prefixes]

    targets: list[tuple[str, str]] = []
    queried: dict[str, str] = {}
    for package in _packages_to_scan(spec):
        import_name = import_name_for(package)
        if import_name in queried:
            logger.info(
                "Skipping %s: import root %r already queried for %s",
                package,
                import_name,
                queried[import_name],
            )
            continue
        queried[import_name] = package
        targets.append((import_name, package))
    return targets


def _interpreter_note(spec: MigrationSpec) -> str:
    """Explain an interpreter bump: CodeQL has no library root to query for it."""
    change = spec.sbom_diff.upgraded.get(INTERPRETER_PACKAGE)
    if change is None:
        return ""
    return (
        f" Interpreter upgrade {change.from_version} -> {change.to_version}: stdlib breakage "
        "is not a library scan; work from the baseline tracebacks."
    )


def _codeql_output_dir() -> tuple[Path, bool]:
    """Working dir for the database and query artifacts, and whether we own it.

    The module default (``./codeql_analysis``) resolves to ``/app`` in the
    container, which ``entrypoint.sh`` never chowns before dropping privileges.
    """
    configured = os.getenv("CODEQL_OUTPUT_DIR")
    if configured:
        path = Path(configured)
        path.mkdir(parents=True, exist_ok=True)
        return path, False
    return Path(tempfile.mkdtemp(prefix="codeql_retrieval_")), True


def _empty_manifest(summary: str) -> OccurrenceManifest:
    return OccurrenceManifest(occurrences=[], search_summary=summary, empty=True)


def _build_database(analyzer: CodeQLAnalyzer, target_root: Path) -> str:
    try:
        return analyzer.create_database(target_root)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"CodeQL database creation failed for {target_root}: {exc.stderr}"
        ) from exc


def _retrieve(spec: MigrationSpec, output_dir: Path) -> OccurrenceManifest:
    target_root = Path(spec.target_repo_path).resolve()
    limits = load_code_retrieval_limits()
    targets = _scan_targets(spec)

    if not targets:
        return _empty_manifest(
            f"CodeQL scan of {target_root} skipped: the SBOM diff lists no library to scan."
            + _interpreter_note(spec)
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
                    row,
                    package_name=package,
                    target_root=target_root,
                    limits=limits,
                    file_cache=file_cache,
                    ecosystem=spec.ecosystem,
                )
                for row in rows
            )
            if occurrence is not None
        ]
        hits_per_package[package] = len(found)
        occurrences.extend(found)

    kept, dropped = dedupe_and_cap(occurrences, limits)
    summary = build_search_summary(
        target_root=target_root,
        hits_per_package=hits_per_package,
        raw_rows=raw_rows,
        kept=len(kept),
        files=len({occurrence.file_path for occurrence in kept}),
        dropped=raw_rows - len(kept),
        failed_packages=failed_packages,
    )
    logger.info(
        "CodeQL retrieval complete: %d occurrences, %d dropped by dedupe/caps",
        len(kept),
        dropped,
    )
    return OccurrenceManifest(
        occurrences=kept, search_summary=summary + _interpreter_note(spec), empty=not kept
    )


def code_retriever_node(state: PipelineState) -> dict[str, Any]:
    """Locate migration-relevant call sites with CodeQL, with no model in the loop."""
    spec = state.migration_spec

    if shutil.which("codeql") is None:
        raise RuntimeError(
            "codeql is not installed or not on PATH - cannot retrieve occurrences"
        )

    started_at = log_agent_invoke_start(
        _NODE_NAME,
        {
            "target_repo_path": str(spec.target_repo_path),
            "ecosystem": spec.ecosystem,
            "scan_targets": _scan_targets(spec),
        },
    )
    output_dir, owned = _codeql_output_dir()
    try:
        manifest = _retrieve(spec, output_dir)
        log_agent_invoke_end(_NODE_NAME, started_at, manifest.model_dump(mode="json"))
    except Exception as exc:
        log_agent_invoke_error(_NODE_NAME, started_at, exc)
        raise
    finally:
        if owned:
            shutil.rmtree(output_dir, ignore_errors=True)

    return {"occurrence_manifest": manifest}
