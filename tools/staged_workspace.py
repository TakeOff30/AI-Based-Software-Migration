"""A per-round working copy for the fixer: edits accumulate in memory, disk stays untouched.

Without it every `compute_diff` was checked against the untouched file, so the fixer never
saw its own edits: it re-read the file, found the old code and proposed the same edit again,
and edits that overlapped an earlier one could not be combined into one patch.

No `from __future__ import annotations`: `tool_guard` coerces arguments from real annotations.
"""

import threading
from pathlib import Path

from langchain_core.tools import StructuredTool

from tools.diff_tools import replace_once
from tools.filesystem import read_lines
from utils.agent_utils import tool_guard


class StagedWorkspace:
    """Files the fixer edited this round, keyed by the path it used, with their staged content."""

    def __init__(self) -> None:
        self._staged: dict[str, str] = {}
        # The agent's tool node may run several tool calls of one turn in threads.
        self._lock = threading.Lock()

    def _current(self, file_path: str) -> str | None:
        if file_path in self._staged:
            return self._staged[file_path]
        path = Path(file_path)
        return path.read_text(encoding="utf-8") if path.is_file() else None

    @tool_guard
    def read_file(self, file_path: str, start_line: int | None = None, end_line: int | None = None) -> dict:
        """Read a file as it is after your edits so far; ``start_line`` / ``end_line`` are 1-based inclusive."""
        with self._lock:
            content = self._current(file_path)
        if content is None:
            return {"status": "error", "message": f"File not found: {file_path}"}
        return read_lines(content, file_path, start_line, end_line)

    @tool_guard
    def compute_diff(self, file_path: str, old_string: str, new_string: str) -> dict:
        """Replace the single occurrence of ``old_string`` with ``new_string`` in ``file_path``.

        The edit applies on top of your earlier edits, and ``read_file`` shows it afterwards.
        ``old_string`` must match the file as ``read_file`` returns it now. Returns the diff of
        this edit, or ``reason`` on error: ``file_not_found``, ``old_string_not_found``,
        ``already_applied``, ``ambiguous_old_string``, ``no_change``, ``invalid_args``.
        """
        with self._lock:
            content = self._current(file_path)
            if content is None:
                return {"status": "error", "reason": "file_not_found", "message": f"File not found: {file_path}"}
            result, merged = replace_once(content, file_path, old_string, new_string)
            if merged is not None:
                self._staged[file_path] = merged
        return result

    def changed_files(self) -> dict[str, str]:
        """Staged content of every file that now differs from disk."""
        with self._lock:
            return {
                path: content
                for path, content in self._staged.items()
                if not Path(path).is_file() or Path(path).read_text(encoding="utf-8") != content
            }

    def tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(self.read_file, name="read_file"),
            StructuredTool.from_function(self.compute_diff, name="compute_diff"),
        ]
