"""Measure a subject on its untouched tree: size, and the required-edit set R.

Runs the same CodeQL analyzer the retriever uses, but with no caps, so the
numbers describe the repository rather than what fits in a prompt.
"""

from __future__ import annotations

import ast
import csv
from pathlib import Path
from typing import Iterable, Mapping

from utils.maven_scan_copy import ResolvingCodeQLAnalyzer
from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from utils.code_retrieval import PrefixSelector
from utils.source_paths import is_production_source_file

from .scoring import UsageRow, required_sites, rows_from_codeql
from .subject import Subject, SubjectMeasurement

_ROW_FIELDS = ("file", "line_start", "line_end", "member", "direct")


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
    repo_root: Path, ecosystem: str, prefixes: Iterable[str], output_dir: Path,
    removed_libraries: Mapping[str, str] | None = None,
) -> list[UsageRow]:
    """Every use of `prefixes` in the repository, one database build, one query per root.

    The pipeline's own CodeQL step narrows prefixes the same way (`PrefixSelector`),
    so the migrator is shown the same R the run is scored against.
    """
    selector = PrefixSelector(prefixes, ecosystem)
    analyzer = ResolvingCodeQLAnalyzer(ecosystem_object(ecosystem), output_dir=output_dir, removed_libraries=removed_libraries)
    db_path = analyzer.create_database(repo_root)
    raw: list[dict[str, str]] = []
    for root in selector.query_roots:
        raw.extend(row for row in analyzer.query([root], db_path, label=root) if selector.match(row, root))
    return rows_from_codeql(raw, repo_root, ecosystem)


def _bound_to_outgoing(tree: ast.AST, prefixes: list[str]) -> set[str]:
    """Names an import binds to the outgoing library (`requests`, `OAuth1Session`, `crypto`)."""
    def outgoing(module: str) -> bool:
        return any(module == p or module.startswith(p + ".") or p.startswith(module + ".") for p in prefixes)

    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if outgoing(alias.name):
                    names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                if outgoing(f"{node.module}.{alias.name}"):
                    names.add(alias.asname or alias.name)
    return names


def _defined_names(tree: ast.AST) -> set[str]:
    """Every name the module binds anywhere: imports, assignments, defs, parameters."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
    return names


def _parse(path: Path) -> ast.AST | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None


def dangling_uses(source_root: Path, target_root: Path, files: Iterable[str], prefixes: Iterable[str]) -> list[UsageRow]:
    """Uses of the outgoing library left behind after their import was removed.

    CodeQL counts a use only through an import, so `requests.Session()` under a
    removed `import requests` is invisible to the residual pass. Here the names the
    original file imported from the outgoing library are looked up in the migrated
    file: each load of such a name that nothing in the file defines any more is a
    leftover. Python only; a migrated file that no longer parses is skipped (its tests fail).
    """
    prefixes = list(prefixes)
    rows: list[UsageRow] = []
    for file in sorted(set(files)):
        before, after = _parse(source_root / file), _parse(target_root / file)
        if before is None or after is None:
            continue
        dangling = _bound_to_outgoing(before, prefixes) - _defined_names(after)
        for node in ast.walk(after):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in dangling:
                rows.append(UsageRow(file=file, line_start=node.lineno, line_end=node.lineno, member=node.id))
    return sorted(rows, key=lambda r: (r.file, r.line_start, r.member))


def mark_direct(rows: Iterable[UsageRow], repo_root: Path, prefixes: Iterable[str]) -> list[UsageRow]:
    """Mark each row direct when its lines name the outgoing library (an import of it, or a name it bound).

    CodeQL also follows values the library returned (`response.choices`, `.data`): those rows are
    flow-derived. They describe how far the library's objects travel, but need no edit of their own
    when the new client returns the same shape, so call-site recall counts only direct rows.
    """
    prefixes = list(prefixes)
    lines_by_file: dict[str, set[int]] = {}
    marked: list[UsageRow] = []
    for row in rows:
        if row.file not in lines_by_file:
            lines_by_file[row.file] = _lines_naming_outgoing(repo_root / row.file, prefixes)
        direct = any(line in lines_by_file[row.file] for line in range(row.line_start, row.line_end + 1))
        marked.append(row.model_copy(update={"direct": direct}))
    return marked


def _lines_naming_outgoing(path: Path, prefixes: list[str]) -> set[int]:
    tree = _parse(path)
    if tree is None:
        return set()
    bound = _bound_to_outgoing(tree, prefixes)
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in bound:
            lines.add(node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and _bound_to_outgoing(ast.Module(body=[node], type_ignores=[]), prefixes):
            lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return lines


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
        r_direct=len(required_sites(row for row in rows if row.direct)),
        files_in_r=len({row.file for row in rows}),
        api_breadth=len({row.member for row in rows}),
        inputs_sha256=subject.measurement_key(),
    )
