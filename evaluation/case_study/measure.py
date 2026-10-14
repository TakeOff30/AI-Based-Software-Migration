"""Measure a subject on its untouched tree: size, and the required-edit set R.

Runs the same CodeQL analyzer the retriever uses, but with no caps, so the
numbers describe the repository rather than what fits in a prompt.
"""

from __future__ import annotations

import ast
import csv
import subprocess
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

    Rows are kept only on files git lists in the tree, compared case-sensitively. On a
    case-insensitive file system (macOS) CodeQL follows an import such as
    `anomalib.models.image.Ganomaly` to the real `ganomaly/` directory and extracts its
    files a second time under the capitalised path; those rows name files that do not exist.
    """
    selector = PrefixSelector(prefixes, ecosystem)
    analyzer = CodeQLAnalyzer(ecosystem_object(ecosystem), output_dir=output_dir)
    db_path = analyzer.create_database(repo_root)
    raw: list[dict[str, str]] = []
    for root in selector.query_roots:
        raw.extend(row for row in analyzer.query([root], db_path, label=root) if selector.match(row, root))
    files = git_files(repo_root)
    return [row for row in rows_from_codeql(raw, repo_root, ecosystem) if row.file in files]


def git_files(repo_root: Path) -> set[str]:
    """Paths under `repo_root` that git tracks or would track, spelled as git stores them.

    Untracked files count: on the migrated tree they are the files the agent added.
    A tree inside another checkout is refused: git would list that checkout's files,
    or none at all if the tree sits under one of its ignored directories.
    """
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=repo_root, check=True, capture_output=True, text=True
    ).stdout.strip()
    if Path(top).resolve() != repo_root.resolve():
        raise ValueError(f"{repo_root} is not the root of a git checkout (enclosing checkout: {top})")
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo_root, check=True, capture_output=True, text=True,
    ).stdout
    return {path for path in listed.split("\0") if path}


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
