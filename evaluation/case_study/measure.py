"""Measure a subject on its untouched tree: size, and the required-edit set R.

Runs the same CodeQL analyzer the retriever uses, but with no caps, so the
numbers describe the repository rather than what fits in a prompt.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from utils.code_retrieval import PrefixSelector
from utils.source_paths import is_production_source_file

from .scoring import UsageRow, required_sites, rows_from_codeql
from .subject import Subject, SubjectMeasurement

_ROW_FIELDS = ("file", "line_start", "line_end", "member")


def ecosystem_object(name: str) -> Ecosystem:
    return MavenEcosystem() if name == "maven" else PyPIEcosystem()


def count_source_files(repo_root: Path, ecosystem: str) -> int:
    """Production source files of the ecosystem, test trees and build dirs excluded."""
    root = repo_root.resolve()
    return sum(
        1
        for path in root.rglob("*")
        if path.is_file() and is_production_source_file(path.relative_to(root), ecosystem)
    )


def codeql_usage_rows(
    repo_root: Path, ecosystem: str, prefixes: Iterable[str], output_dir: Path
) -> list[UsageRow]:
    """Every use of `prefixes` in the repository, one database build, one query per root.

    The pipeline's own CodeQL step narrows prefixes the same way (`PrefixSelector`),
    so the migrator is shown the same R the run is scored against.
    """
    selector = PrefixSelector(prefixes, ecosystem)
    analyzer = CodeQLAnalyzer(ecosystem_object(ecosystem), output_dir=output_dir)
    db_path = analyzer.create_database(repo_root)
    raw: list[dict[str, str]] = []
    for root in selector.query_roots:
        raw.extend(row for row in analyzer.query([root], db_path, label=root) if selector.match(row, root))
    return rows_from_codeql(raw, repo_root, ecosystem)


def write_rows_csv(rows: Iterable[UsageRow], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_ROW_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.model_dump())


def read_rows_csv(path: Path) -> list[UsageRow]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return [UsageRow.model_validate(row) for row in csv.DictReader(handle)]


def measure_subject(subject: Subject, repo_root: Path, rows: list[UsageRow]) -> SubjectMeasurement:
    """Size covariates from the tree plus what R says about the migration's spread."""
    return SubjectMeasurement(
        subject_id=subject.id,
        files_total=count_source_files(repo_root, subject.ecosystem),
        r_size=len(required_sites(rows)),
        files_in_r=len({row.file for row in rows}),
        api_breadth=len({row.member for row in rows}),
    )
