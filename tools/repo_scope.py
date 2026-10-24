"""The agents' file tools, confined to the task repository."""

from __future__ import annotations

import functools
import inspect
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from tools import diff_tools, filesystem
from utils.agent_utils import tool_guard
from utils.source_paths import is_git_path

SCOPE_NOTE = (
    "Paths are absolute or relative to the task repository; paths outside it, and its .git "
    "directory, are refused."
)


class RepoScopedFileTools:
    """File tools bound to one repository; a path resolving outside it is refused.

    Unconfined, the fixer read /etc/passwd and /proc/self/environ (the process
    environment, API keys included) while it searched for a clone that had been deleted.
    `.git` is refused too: the repository's history must not reach the agents.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def resolve(self, path: str) -> Path | None:
        """The real path (symlinks followed) when it lies inside the repository and outside .git, else None."""
        resolved = self._absolute(path).resolve()
        if not resolved.is_relative_to(self.root) or is_git_path(resolved.relative_to(self.root)):
            return None
        return resolved

    def _absolute(self, path: str) -> Path:
        candidate = Path(path)
        return candidate if candidate.is_absolute() else self.root / candidate

    def _outside(self, path: str) -> dict[str, Any]:
        resolved = self._absolute(path).resolve()
        if resolved.is_relative_to(self.root) and is_git_path(resolved.relative_to(self.root)):
            return {
                "status": "error",
                "reason": "git_metadata",
                "message": f"{path} is inside the repository's .git directory, which is not part of the task.",
            }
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
        listing = filesystem.list_files(str(resolved))
        if listing.get("status") == "success" and ".git/" in listing["directories"]:
            listing["directories"].remove(".git/")
            listing["total"] -= 1
        return listing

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
        found = filesystem.grep_pattern(pattern, str(resolved), file_extensions, context_lines, max_results)
        if found.get("status") == "success":
            found["matches"] = [m for m in found["matches"] if not is_git_path(m["file_path"])]
            found["total_matches"] = len(found["matches"])
        return found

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
