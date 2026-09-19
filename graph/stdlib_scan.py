"""Which standard-library modules a CodeQL scan should cover for an interpreter upgrade.

The SBOM diff carries the interpreter as the pseudo-package `python`. CodeQL
lists stdlib uses like any other import, but scanning the whole stdlib would
bury the manifest. The plan keeps the scan to the modules the repo imports,
in one query; the `InterpreterJudge` then keeps only the rows it judges
`removed`, so what reaches the manifest is stdlib breakage.
"""

from __future__ import annotations

import ast
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

from candidate_retrieval.services.runtime_surface import REMOVED_STDLIB_MODULES
from graph.api_status import InterpreterJudge
from models import VersionChange
from models.input_layer import MigrationSpec
from models.input_layer.sbom_diff import INTERPRETER_PACKAGE

logger = logging.getLogger(__name__)

#: Directories whose Python files are not the project's own code.
_SKIPPED_DIRS = frozenset(
    {".git", ".venv", "venv", "env", "node_modules", "__pycache__", "build", "dist",
     "site-packages", ".tox", ".eggs"}
)


def imported_top_level_modules(root: Path) -> set[str]:
    """First segment of every absolute import in the repo's Python files."""
    found: set[str] = set()
    for path in root.rglob("*.py"):
        if _SKIPPED_DIRS & set(path.relative_to(root).parts[:-1]):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
    return found


@dataclass(frozen=True)
class StdlibScanPlan:
    """Stdlib modules to query, all in one CodeQL run under the package `python`."""

    change: VersionChange | None = None
    modules: tuple[str, ...] = ()
    #: `none` (no interpreter upgrade), `imports` (the imported stdlib modules) or
    #: `unavailable` (no new interpreter to judge with: nothing is scanned).
    basis: str = "none"

    @property
    def covered(self) -> bool:
        return self.basis == "imports"

    def note(self) -> str:
        if self.change is None:
            return ""
        label = f"Stdlib scan for Python {self.change.from_version} -> {self.change.to_version}"
        if self.basis == "unavailable":
            return f" {label} skipped: no interpreter available to judge stdlib uses."
        if not self.modules:
            return f" {label}: the repo imports no stdlib module."
        return (
            f" {label}: {len(self.modules)} imported stdlib modules ({', '.join(self.modules)}); "
            "only uses the old interpreter resolves and the new one rejects are kept."
        )


class StdlibScanPlanner:
    def __init__(self, judge: InterpreterJudge | None) -> None:
        self._judge = judge

    def plan(self, spec: MigrationSpec) -> StdlibScanPlan:
        change = spec.sbom_diff.upgraded.get(INTERPRETER_PACKAGE)
        if change is None or spec.ecosystem != "pypi":
            return StdlibScanPlan()
        if self._judge is None or not self._judge.available:
            return StdlibScanPlan(change=change, basis="unavailable")
        # Modules removed outright (`imp`, `distutils`) are absent from today's
        # `sys.stdlib_module_names`; the removed list and the old surface know them.
        stdlib = set(sys.stdlib_module_names) | REMOVED_STDLIB_MODULES | self._judge.known_modules
        imported = imported_top_level_modules(Path(spec.target_repo_path).resolve())
        return StdlibScanPlan(change, tuple(sorted(imported & stdlib)), "imports")
