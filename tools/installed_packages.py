"""Read-only view of the target libraries' files as installed in the test environment.

Gemini CLI can open the installed target in its container; the pipeline's fixer could read only
the repository and was told to "inspect the environment", which it could not. The
target-library node copies the target distributions out of the subject image once per run and
registers the copy here for the run's repository; the fixer's and the reviewer's toolsets then
include list, read and grep over it. Nothing here writes.

No `from __future__ import annotations`: `tool_guard` coerces arguments from real annotations.
"""

import threading
from pathlib import Path

from langchain_core.tools import StructuredTool

from tools import filesystem
from tools.repo_scope import RepoScopedFileTools
from utils.agent_utils import tool_guard

_views: dict[Path, Path] = {}
_lock = threading.Lock()


def register_installed_packages(repo_root: Path | str, view_root: Path | str | None) -> None:
    """Offer `view_root` to the agents working on `repo_root`; None withdraws it."""
    key = Path(repo_root).resolve()
    with _lock:
        if view_root is None:
            _views.pop(key, None)
        else:
            _views[key] = Path(view_root).resolve()


def installed_package_tools(repo_root: Path | str) -> list[StructuredTool]:
    """The view's tools for `repo_root`, or none when no view is registered for it."""
    with _lock:
        view_root = _views.get(Path(repo_root).resolve())
    if view_root is None or not view_root.is_dir():
        return []
    return InstalledPackageView(view_root).tools()


class InstalledPackageView(RepoScopedFileTools):
    """List, read and grep inside the copied site-packages tree; any other path is refused."""

    MAX_READ_LINES = 400

    def _outside(self, path: str) -> dict:
        return {
            "status": "error",
            "reason": "outside_installed_packages",
            "message": f"{path} is outside the installed packages {self.root}; use a path inside it.",
        }

    @tool_guard
    def list_installed_package(self, directory: str = "") -> dict:
        """List one directory of the installed target libraries ('' for the top level)."""
        resolved = self.resolve(directory or ".")
        if resolved is None:
            return self._outside(directory)
        return filesystem.list_files(str(resolved))

    @tool_guard
    def read_installed_package_file(self, file_path: str, start_line: int = 1, end_line: int | None = None) -> dict:
        """Read a file of the installed target libraries, at most 400 lines per call."""
        resolved = self.resolve(file_path)
        if resolved is None:
            return self._outside(file_path)
        first = max(1, start_line)
        last = first + self.MAX_READ_LINES - 1 if end_line is None else min(end_line, first + self.MAX_READ_LINES - 1)
        return filesystem.read_file(str(resolved), first, last)

    @tool_guard
    def grep_installed_packages(self, pattern: str, directory: str = "", max_results: int = 50) -> dict:
        """Regex search in the source files (.py, .pyi, .java) of the installed target libraries, with 2 lines of context."""
        resolved = self.resolve(directory or ".")
        if resolved is None:
            return self._outside(directory)
        return filesystem.grep_pattern(pattern, str(resolved), [".py", ".pyi", ".java"], 2, max_results)

    def tools(self, *names: str) -> list[StructuredTool]:
        top_level = ", ".join(sorted(f"{p.name}/" for p in self.root.iterdir() if p.is_dir()))
        scope = (
            f" Read-only: the target libraries' files as installed in the test environment ({top_level}),"
            f" laid out as in site-packages under {self.root}. Paths are relative to it or absolute inside it."
        )
        read = self.read_installed_package_file

        def read_installed_package_file(file_path: str, start_line: int = 1, end_line: int | None = None):
            return filesystem.render_read(read(file_path, start_line, end_line))

        read_installed_package_file.__doc__ = read.__doc__
        methods = [self.list_installed_package, read_installed_package_file, self.grep_installed_packages]
        return [
            StructuredTool.from_function(method, name=method.__name__, description=f"{method.__doc__}{scope}")
            for method in methods
        ]
