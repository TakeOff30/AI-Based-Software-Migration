"""Check the patched tree's uses of the target libraries against their installed surface.

The CodeQL rescan judges the source library only: in the dspy run it reported 0 remaining while
the code called `any_llm` members that do not exist. This check reads every Python file that
mentions a target import root and reports module members the surface does not have.

```
per file that mentions a root, one finding per missing member with the places it is used:
    import any_llm.types as t          t -> any_llm.types        (module must exist)
    from any_llm import completion     any_llm.completion        (must exist)
    any_llm.text_completion(...)       walk the dotted chain while it names modules;
                                       the first name the module lacks is reported
    import any_llm_sdk                 the distribution's name, not its import root -> reported
```

Attributes of classes and of call results are not judged: pydantic fields and attributes set in
`__init__` are not in the surface.
"""

from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator

from models import Blackboard
from models.research import TargetLibrarySurface
from utils.code_retrieval import naive_import_name

#: Members reported, and locations named per member; enough to steer one fixer round.
MAX_FINDINGS = 40
MAX_LOCATIONS = 4
_SKIPPED_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "site-packages", "__pycache__", ".tox", "build", "dist"})


def nonexistent_target_members(root: Path, surfaces: list[TargetLibrarySurface]) -> list[str]:
    """One line per missing member, with where it is used:
    `any_llm.Choices does not exist in any-llm-sdk 1.12.1 (dspy/clients/lm.py:12, +3 more)`."""
    by_root = {module: surface for surface in surfaces for module in surface.import_roots}
    wrong_names = {
        naive_import_name(surface.distribution): surface
        for surface in surfaces
        if naive_import_name(surface.distribution) not in surface.import_roots
    }
    if not by_root:
        return []
    locations: dict[str, set[tuple[str, int]]] = {}
    for path in _python_files(root):
        source = path.read_text(encoding="utf-8", errors="replace")
        if not any(name in source for name in [*by_root, *wrong_names]):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        relative = path.relative_to(root).as_posix()
        for line, message in _FileCheck(by_root, wrong_names).run(tree):
            locations.setdefault(message, set()).add((relative, line))
    ordered = sorted(locations.items(), key=lambda item: (min(item[1]), item[0]))
    findings = [f"{message} ({_where(sorted(places))})" for message, places in ordered[:MAX_FINDINGS]]
    if len(ordered) > MAX_FINDINGS:
        findings.append(f"... and {len(ordered) - MAX_FINDINGS} more members")
    return findings


def _where(places: list[tuple[str, int]]) -> str:
    named = ", ".join(f"{file}:{line}" for file, line in places[:MAX_LOCATIONS])
    return named + (f", +{len(places) - MAX_LOCATIONS} more" if len(places) > MAX_LOCATIONS else "")


def _python_files(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*.py")):
        if not _SKIPPED_DIRS.intersection(path.relative_to(root).parts[:-1]):
            yield path


class _FileCheck(ast.NodeVisitor):
    def __init__(self, by_root: dict[str, TargetLibrarySurface], wrong_names: dict[str, TargetLibrarySurface]) -> None:
        self._by_root = by_root
        self._wrong_names = wrong_names
        #: Local name -> the dotted module path or member it stands for.
        self._aliases: dict[str, str] = {}
        self._findings: list[tuple[int, str]] = []

    def run(self, tree: ast.AST) -> list[tuple[int, str]]:
        self.visit(tree)
        return self._findings

    def _surface(self, dotted: str) -> TargetLibrarySurface | None:
        return self._by_root.get(dotted.split(".", 1)[0])

    def _missing(self, line: int, dotted: str, surface: TargetLibrarySurface) -> None:
        version = surface.installed_version or surface.requested_version or ""
        self._findings.append((line, f"{dotted} does not exist in {surface.distribution} {version}".rstrip()))

    def _wrong_root(self, line: int, module: str) -> bool:
        surface = self._wrong_names.get(module.split(".", 1)[0])
        if surface is None:
            return False
        version = surface.installed_version or surface.requested_version or ""
        roots = ", ".join(surface.import_roots)
        self._findings.append(
            (line, f"{module.split('.', 1)[0]} is not a module of {surface.distribution} {version}; import {roots}")
        )
        return True

    def _known_module(self, line: int, dotted: str, surface: TargetLibrarySurface) -> bool:
        """Whether every prefix of `dotted` is a module; the first one that is not is reported."""
        parts = dotted.split(".")
        for end in range(2, len(parts) + 1):
            prefix = ".".join(parts[:end])
            if surface.kind(prefix) != "module":
                if surface.kind(prefix) is None:
                    self._missing(line, prefix, surface)
                return False
        return True

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if self._wrong_root(node.lineno, alias.name):
                continue
            surface = self._surface(alias.name)
            if surface is None or not self._known_module(node.lineno, alias.name, surface):
                continue
            if alias.asname:
                self._aliases[alias.asname] = alias.name
            else:
                root = alias.name.split(".", 1)[0]
                self._aliases[root] = root

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module
        if node.level or not module or self._wrong_root(node.lineno, module):
            return
        surface = self._surface(module)
        if surface is None or not self._known_module(node.lineno, module, surface):
            return
        for alias in node.names:
            if alias.name == "*":
                continue
            dotted = f"{module}.{alias.name}"
            if surface.kind(dotted) is None:
                self._missing(node.lineno, dotted, surface)
                continue
            self._aliases[alias.asname or alias.name] = dotted

    def visit_Attribute(self, node: ast.Attribute) -> None:
        chain = _dotted_chain(node)
        if chain is not None and chain[0] in self._aliases:
            self._check_chain(node.lineno, self._aliases[chain[0]], chain[1:])
        self.generic_visit(node)

    def _check_chain(self, line: int, start: str, attributes: list[str]) -> None:
        surface = self._surface(start)
        if surface is None:
            return
        current = start
        for name in attributes:
            if surface.kind(current) != "module":
                return
            candidate = f"{current}.{name}"
            if surface.kind(candidate) is None:
                self._missing(line, candidate, surface)
                return
            current = candidate


def _dotted_chain(node: ast.Attribute) -> list[str] | None:
    """`a.b.c` -> ["a", "b", "c"]; None when the chain does not start at a plain name."""
    parts: list[str] = []
    current: Any = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    return [current.id, *reversed(parts)]


@lru_cache(maxsize=8)
def _load_surface(path: str, mtime: float) -> TargetLibrarySurface:
    return TargetLibrarySurface.load(path)


def load_target_surfaces(board: Blackboard) -> list[TargetLibrarySurface]:
    """The full surfaces the target-library node saved; libraries without a readable file are left out."""
    surfaces = []
    for library in board.target_libraries:
        path = Path(library.surface_file) if library.surface_file else None
        if path is not None and path.is_file():
            surfaces.append(_load_surface(str(path), path.stat().st_mtime))
    return surfaces


def record_nonexistent_target_members(board: Blackboard) -> list[str] | None:
    """Check the patched tree and keep the findings on the board; None when no surface is known."""
    surfaces = load_target_surfaces(board)
    if not surfaces:
        return None
    board.nonexistent_target_members = nonexistent_target_members(Path(board.spec.target_repo_path), surfaces)
    return board.nonexistent_target_members


def with_target_member_check(rescan: Callable[[Blackboard], dict[str, Any]]) -> Callable[[Blackboard], dict[str, Any]]:
    """`rescan` preceded by the member check; its findings join the payload the orchestrator sees.

    The check runs first, so a failing CodeQL rescan still leaves the findings on the board.
    """

    def rescan_and_check(board: Blackboard) -> dict[str, Any]:
        members = record_nonexistent_target_members(board)
        payload = rescan(board)
        if members is not None:
            payload["nonexistent_target_members"] = members
        return payload

    return rescan_and_check
