"""The agents' file tools, confined to the task repository."""

from __future__ import annotations

import inspect
import os
import threading
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from tools import diff_tools, filesystem
from utils.agent_utils import tool_guard

_SCOPE_NOTE = (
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
        return _SCOPE_NOTE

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
                getattr(self, name),
                description=f"{inspect.getdoc(unconfined[name])}\n\n{self._notes(name)}",
            )
            for name in names
        ]


def fixer_max_reads() -> int:
    """``read_file`` calls one fixer pass may make (``FIXER_MAX_READS``)."""
    return int(os.getenv("FIXER_MAX_READS", "40"))


class FixerWorkingCopy(RepoScopedFileTools):
    """The fixer's file tools for one pass: its edits accumulate on an in-memory copy.

    Each ``compute_diff`` edits the copy, so later edits see earlier ones and an edit of text
    an earlier edit replaced fails at once; ``read_file`` shows the edited text. Nothing is
    written to disk: the reviewed batch is applied later. Without this, every edit was checked
    against the untouched file, and the batch builder, which replays them in order, dropped
    the wave when two of them overlapped. Reads are budgeted because Gemini 3.8 Flash's fixer
    read 80-92 times on five tasks without ever calling ``compute_diff``.
    """

    def __init__(self, root: Path | str, *, max_reads: int | None = None) -> None:
        super().__init__(root)
        self.max_reads = fixer_max_reads() if max_reads is None else max_reads
        self.reads = 0
        self._edited: dict[Path, str] = {}
        # One AI turn may issue parallel tool calls, which ToolNode runs on threads.
        self._lock = threading.Lock()

    def _notes(self, name: str) -> str:
        notes = {
            "read_file": (
                f" Shows your edits so far. At most {self.max_reads} reads per pass: read what the"
                " failing tests and the manifest point to, then propose edits."
            ),
            "compute_diff": (
                " Edits accumulate in a working copy: old_string must match the file as your earlier"
                " edits left it."
            ),
        }
        return _SCOPE_NOTE + notes.get(name, "")

    @tool_guard
    def read_file(self, file_path: str, start_line: int | None = None, end_line: int | None = None) -> dict:
        """Read a repository file as the working copy has it."""
        resolved = self.resolve(file_path)
        if resolved is None:
            return self._outside(file_path)
        with self._lock:
            if self.reads >= self.max_reads:
                return {
                    "status": "budget_exhausted",
                    "message": (
                        f"The read budget of {self.max_reads} reads for this pass is used up. Do not read"
                        " more: propose your edits now with compute_diff from what you have read."
                    ),
                }
            self.reads += 1
            edited = self._edited.get(resolved)
        if edited is None:
            return filesystem.read_file(str(resolved), start_line, end_line)
        return {**filesystem.read_text_lines(edited, start_line, end_line), "file_path": str(resolved)}

    @tool_guard
    def compute_diff(
        self,
        file_path: str,
        old_string: str = "",
        new_string: str = "",
        original_content: str = "",
        modified_content: str = "",
    ) -> dict:
        """Diff of an edit to the working copy of a repository file."""
        resolved = self.resolve(file_path)
        if resolved is None:
            return self._outside(file_path)
        # The full-file form diffs whatever text it is given, so an excerpt produced a hunk at
        # line 1 that could not apply; on the working copy it is an ordinary edit of that text.
        full_form = bool(original_content or modified_content)
        if full_form:
            if old_string or new_string:
                return diff_tools.compute_diff(str(resolved), old_string, new_string, original_content, modified_content)
            old_string, new_string = original_content, modified_content
        if not (old_string and new_string) or old_string == new_string:
            return diff_tools.compute_diff(str(resolved), old_string, new_string)
        if not resolved.is_file():
            return {"status": "error", "reason": "file_not_found", "message": f"File not found: {file_path}"}
        with self._lock:
            current = self._edited.get(resolved)
            if current is None:
                current = resolved.read_text(encoding="utf-8")
            result, merged = diff_tools.replace_once(
                current,
                old_string,
                new_string,
                str(resolved),
                not_found_hint=(
                    "Your earlier edits to this file already changed that text: read_file shows the"
                    " current version; match it exactly."
                    if resolved in self._edited
                    else "Re-read the file and match exactly."
                ),
            )
            if merged is not None:
                self._edited[resolved] = merged
        if full_form and result.get("reason") == "old_string_not_found":
            result = {
                **result,
                "reason": "original_content_not_found",
                "message": "original_content must be the whole file or an exact excerpt of it; prefer old_string/new_string.",
            }
        return result
