"""The agents' file tools, confined to the task repository."""

from __future__ import annotations

import functools
import inspect
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from tools import diff_tools, filesystem
from utils.agent_utils import tool_guard

SCOPE_NOTE = (
    "Paths are absolute or relative to the task repository; paths outside it are refused."
)


class RepoScopedFileTools:
    """File tools bound to one repository; a path resolving outside it is refused.

    Unconfined, the fixer read /etc/passwd and /proc/self/environ (the process
    environment, API keys included) while it searched for a clone that had been deleted.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def resolve(self, path: str) -> Path | None:
        """The real path (symlinks followed) when it lies inside the repository, else None."""
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve()
        return resolved if resolved.is_relative_to(self.root) else None

    def _outside(self, path: str) -> dict[str, Any]:
        return {
            "status": "error",
            "reason": "outside_repository",
            "message": f"{path} is outside the task repository {self.root}; use a path inside it.",
        }

    @tool_guard
    def list_files(self, directory: str) -> dict:
        """List a repository directory."""
        resolved = self.resolve(directory)
        if resolved is None:
            return self._outside(directory)
        return filesystem.list_files(str(resolved))

    @tool_guard
    def read_file(self, file_path: str, start_line: int | None = None, end_line: int | None = None) -> dict:
        """Read a repository file."""
        resolved = self.resolve(file_path)
        if resolved is None:
            return self._outside(file_path)
        return filesystem.read_file(str(resolved), start_line, end_line)

    @tool_guard
    def grep_pattern(
        self,
        pattern: str,
        directory: str,
        file_extensions: list[str] = [],
        context_lines: int = 3,
        max_results: int = 200,
    ) -> dict:
        """Regex search under a repository directory."""
        resolved = self.resolve(directory)
        if resolved is None:
            return self._outside(directory)
        return filesystem.grep_pattern(pattern, str(resolved), file_extensions, context_lines, max_results)

    @tool_guard
    def compute_diff(
        self,
        file_path: str,
        old_string: str = "",
        new_string: str = "",
        original_content: str = "",
        modified_content: str = "",
    ) -> dict:
        """Diff of an edit to a repository file."""
        resolved = self.resolve(file_path)
        if resolved is None:
            return self._outside(file_path)
        return diff_tools.compute_diff(str(resolved), old_string, new_string, original_content, modified_content)

    def _notes(self, name: str) -> str:
        """What a tool's description adds to the unconfined tool's."""
        return SCOPE_NOTE

    def _for_model(self, name: str):
        method = getattr(self, name)
        if name != "read_file":
            return method

        @functools.wraps(method)
        def read_file(*args, **kwargs):
            return filesystem.render_read(method(*args, **kwargs))

        return read_file

    def tools(self, *names: str) -> list[StructuredTool]:
        """The named tools, each described like the unconfined tool plus this toolset's rules."""
        unconfined = {
            "list_files": filesystem.list_files,
            "read_file": filesystem.read_file,
            "grep_pattern": filesystem.grep_pattern,
            "compute_diff": diff_tools.compute_diff,
        }
        return [
            StructuredTool.from_function(
                self._for_model(name),
                description=f"{inspect.getdoc(unconfined[name])}\n\n{self._notes(name)}",
            )
            for name in names
        ]
