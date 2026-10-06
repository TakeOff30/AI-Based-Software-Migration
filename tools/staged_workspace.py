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

    #: Lines an `old_string` may span. Asked to rewrite whole files, Nemotron sent 650-line
    #: old_strings that never matched exactly: six of six failed, at ~12k output tokens each.
    MAX_EDIT_LINES = 60
    #: Lines one `read_file` call returns. A whole 4,000-line module is ~34k tokens, and every
    #: read stays in the agent's context for the rest of the round.
    MAX_READ_LINES = 400

    def __init__(self) -> None:
        self._staged: dict[str, str] = {}
        #: (path, first line, last line) -> the text last returned for that window.
        self._last_reads: dict[tuple[str, int, int], str] = {}
        # The agent's tool node may run several tool calls of one turn in threads.
        self._lock = threading.Lock()

    def _current(self, file_path: str) -> str | None:
        if file_path in self._staged:
            return self._staged[file_path]
        path = Path(file_path)
        return path.read_text(encoding="utf-8") if path.is_file() else None

    @tool_guard
    def read_file(self, file_path: str, start_line: int | None = None, end_line: int | None = None) -> dict:
        """Read a file as it is after your edits so far, at most 400 lines per call.

        ``start_line`` / ``end_line`` are 1-based and inclusive; read a large file in ranges
        around the lines the manifest lists.
        """
        with self._lock:
            content = self._current(file_path)
            if content is None:
                return {"status": "error", "message": f"File not found: {file_path}"}
            total = len(content.splitlines())
            first = max(1, start_line or 1)
            last = min(end_line or total, total, first + self.MAX_READ_LINES - 1)
            result = read_lines(content, file_path, first, last)
            window = (file_path, first, last)
            if self._last_reads.get(window) == result["content"]:
                return {
                    "status": "success",
                    "file_path": file_path,
                    "returned_lines": result["returned_lines"],
                    "note": "unchanged since your last read of these lines; use that read.",
                }
            self._last_reads[window] = result["content"]
        if last < min(end_line or total, total):
            result["note"] = (
                f"File has {total} lines; returned {first}-{last}. Read other parts with "
                "start_line/end_line around the lines the manifest lists."
            )
        return result

    @tool_guard
    def compute_diff(self, file_path: str, old_string: str, new_string: str) -> dict:
        """Replace the single occurrence of ``old_string`` with ``new_string`` in ``file_path``.

        The edit applies on top of your earlier edits, and ``read_file`` shows it afterwards.
        ``old_string`` must match the file as ``read_file`` returns it now and span at most 60
        lines: one edit per change. Returns the diff of this edit, or ``reason`` on error:
        ``file_not_found``, ``old_string_not_found``, ``old_string_too_long``,
        ``already_applied``, ``ambiguous_old_string``, ``no_change``, ``invalid_args``.
        """
        span = old_string.count("\n") + 1
        if span > self.MAX_EDIT_LINES:
            return {
                "status": "error",
                "reason": "old_string_too_long",
                "message": (
                    f"old_string spans {span} lines; at most {self.MAX_EDIT_LINES} are accepted. Make one "
                    "compute_diff per change, with the lines you change and a little context."
                ),
                "file_path": file_path,
            }
        with self._lock:
            content = self._current(file_path)
            if content is None:
                return {"status": "error", "reason": "file_not_found", "message": f"File not found: {file_path}"}
            result, merged = replace_once(content, file_path, old_string, new_string)
            if merged is not None:
                self._staged[file_path] = merged
        return result

    def stage(self, file_path: str, content: str) -> None:
        """Start the round with ``content`` for ``file_path`` (e.g. an earlier round's edits)."""
        with self._lock:
            self._staged[file_path] = content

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
