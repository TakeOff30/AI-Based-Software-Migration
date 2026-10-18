"""Measure a subject on its untouched tree: size, and the required-edit set R.

Runs the same CodeQL analyzer the retriever uses, but with no caps, so the
numbers describe the repository rather than what fits in a prompt.
"""

from __future__ import annotations

import ast
import csv
import re
import subprocess
from pathlib import Path
from typing import Iterable, Mapping

from utils.maven_scan_copy import ResolvingCodeQLAnalyzer
from utils.code_retrieval import PrefixSelector
from utils.source_paths import SOURCE_SUFFIX, is_production_source_file

from .scoring import LibraryPatch, UsageRow, required_sites, rows_from_codeql
from .subject import Subject, SubjectMeasurement, ecosystem_object

_ROW_FIELDS = ("file", "line_start", "line_end", "member", "direct")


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

    Rows are kept only on files git lists in the tree, compared case-sensitively. On a
    case-insensitive file system (macOS) CodeQL follows an import such as
    `anomalib.models.image.Ganomaly` to the real `ganomaly/` directory and extracts its
    files a second time under the capitalised path; those rows name files that do not exist.
    """
    selector = PrefixSelector(prefixes, ecosystem)
    analyzer = ResolvingCodeQLAnalyzer(ecosystem_object(ecosystem), output_dir=output_dir, removed_libraries=removed_libraries)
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


def target_library_patches(
    source_root: Path, target_root: Path, scope: Iterable[str], roots: Iterable[str], *, ecosystem: str = "pypi"
) -> list[LibraryPatch]:
    """Writes onto the target library's namespace that the migrated production code added.

    Python: an assignment (plain or augmented) to an attribute reached through a name the file bound by
    importing the library, a `setattr` on such a name, or a `sys.modules` entry under one of `roots`.
    Java cannot reassign a library's members; its counterpart is a class declared in the library's own
    package (`package com.google.gson.internal;`), which joins or shadows the library on the classpath.
    Writes the untouched tree already had are left out, as are test files and files outside `scope`.
    A flag for the analysis: the Gemini CLI pilot on dspy passed every oracle test through a shim that
    assigned litellm's names onto `any_llm` at import, which no other score records.
    """
    roots = tuple(roots)
    if not roots:
        return []
    before = {(p.file, p.target, p.kind) for p in _library_patches_in_tree(source_root, scope, roots, ecosystem)}
    return [
        p for p in _library_patches_in_tree(target_root, scope, roots, ecosystem)
        if (p.file, p.target, p.kind) not in before
    ]


def _library_patches_in_tree(root: Path, scope: Iterable[str], roots: tuple[str, ...], ecosystem: str) -> list[LibraryPatch]:
    root = root.resolve()
    suffix = SOURCE_SUFFIX[ecosystem]
    patches: list[LibraryPatch] = []
    for folder in list(scope) or ["."]:
        base = root / folder
        paths = [base] if base.is_file() else sorted(base.rglob(f"*{suffix}")) if base.is_dir() else []
        for path in paths:
            relative = path.relative_to(root).as_posix()
            if not is_production_source_file(Path(relative), ecosystem):
                continue
            if ecosystem == "maven":
                patches.extend(_java_classes_in_library_package(relative, path, roots))
            elif (tree := _parse(path)) is not None:
                patches.extend(_library_patches_in_file(relative, tree, roots))
    return sorted(patches, key=lambda p: (p.file, p.line, p.target))


_JAVA_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_JAVA_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)


def _java_classes_in_library_package(file: str, path: Path, roots: tuple[str, ...]) -> list[LibraryPatch]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    # Comments are blanked line for line, so the package declaration keeps its line number.
    code = _JAVA_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    match = _JAVA_PACKAGE.search(code)
    if match is None:
        return []
    package = match.group(1)
    if not any(package == r or package.startswith(r + ".") for r in roots):
        return []
    line = code.count("\n", 0, match.start(1)) + 1
    return [LibraryPatch(file=file, line=line, target=f"{package}.{path.stem}", kind="package")]


def _library_patches_in_file(file: str, tree: ast.AST, roots: tuple[str, ...]) -> list[LibraryPatch]:
    def in_library(module: str) -> bool:
        return any(module == r or module.startswith(r + ".") for r in roots)

    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if in_library(alias.name):
                    aliases[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0 and in_library(node.module):
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def library_path(node: ast.expr) -> str | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name) and node.id in aliases:
            return ".".join([aliases[node.id], *reversed(parts)])
        return None

    patches: list[LibraryPatch] = []
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and (path := library_path(target)):
                patches.append(LibraryPatch(file=file, line=target.lineno, target=path, kind="attribute"))
            elif (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Attribute) and target.value.attr == "modules"
                and isinstance(target.value.value, ast.Name) and target.value.value.id == "sys"
                and isinstance(target.slice, ast.Constant) and isinstance(target.slice.value, str)
                and in_library(target.slice.value)
            ):
                patches.append(LibraryPatch(
                    file=file, line=target.lineno, target=f"sys.modules['{target.slice.value}']", kind="sys_modules"))
        if (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setattr"
            and len(node.args) >= 2 and (path := library_path(node.args[0]))
        ):
            name = node.args[1].value if isinstance(node.args[1], ast.Constant) else "?"
            patches.append(LibraryPatch(file=file, line=node.lineno, target=f"{path}.{name}", kind="setattr"))
    return patches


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
