"""A per-round working copy for the fixer: edits accumulate in memory, disk stays untouched.

Without it every `compute_diff` was checked against the untouched file, so the fixer never
saw its own edits: it re-read the file, found the old code and proposed the same edit again,
and edits that overlapped an earlier one could not be combined into one patch.

No `from __future__ import annotations`: `tool_guard` coerces arguments from real annotations.
"""

import ast
import os
import threading
from pathlib import Path

from pyflakes import checker, messages

from tools import diff_tools, filesystem
from tools.installed_packages import installed_package_tools
from tools.repo_scope import SCOPE_NOTE, RepoScopedFileTools
from utils.agent_utils import tool_guard


def fixer_max_reads() -> int:
    """``read_file`` calls one fixer round may make (``FIXER_MAX_READS``)."""
    return int(os.getenv("FIXER_MAX_READS", "40"))


def _parse_error(source: str) -> SyntaxError | None:
    try:
        ast.parse(source)
    except SyntaxError as exc:
        return exc
    return None


def _syntax_break(path: Path, before: str, after: str) -> str | None:
    """Why an edit is refused when it turns a parseable Python file into one that is not."""
    if path.suffix != ".py" or _parse_error(before) is not None or (exc := _parse_error(after)) is None:
        return None
    return (
        f"Not applied: the edit leaves the file unparseable ({exc.msg} at line {exc.lineno}). Write quotes"
        " and newlines in new_string as plain characters, not escaped, and change a whole statement in one edit."
    )


def _undefined_names(source: str) -> dict[str, int]:
    """Undefined name -> first line it is used on (pyflakes); empty when the file does not parse."""
    if _parse_error(source) is not None:
        return {}
    found: dict[str, int] = {}
    for message in checker.Checker(ast.parse(source)).messages:
        if isinstance(message, messages.UndefinedName):
            found.setdefault(message.message_args[0], message.lineno)
    return found


class StagedWorkspace(RepoScopedFileTools):
    """The fixer's file tools for one round, confined to the repository.

    ```
    compute_diff(file, old, new):
        content = staged[file] if file was edited this round else disk content
        check old occurs exactly once in content        # diff_tools.replace_once
        staged[file] = content with old replaced by new
    read_file(file)  -> a window of staged[file] or of the disk content, within the read budget
    changed_files()  -> {file: staged content} for files that now differ from disk
    ```

    Files are keyed by their resolved path inside the repository.
    """

    #: Above this many lines a failed edit is told to go in pieces. Nemotron sent whole
    #: 650-line files as old_string and none matched (six of six, ~12k output tokens each);
    #: Gemini sends whole functions that do match, so size alone is no reason to refuse.
    LARGE_EDIT_LINES = 60
    #: Lines one `read_file` call returns. A whole 4,000-line module is ~34k tokens, and every
    #: read stays in the agent's context for the rest of the round.
    MAX_READ_LINES = 400

    def __init__(self, root: Path | str, *, max_reads: int | None = None) -> None:
        super().__init__(root)
        #: Reads are budgeted because Gemini 3.8 Flash's fixer read 80-92 times on five
        #: tasks without ever calling ``compute_diff``.
        self.max_reads = fixer_max_reads() if max_reads is None else max_reads
        self.reads = 0
        self._staged: dict[Path, str] = {}
        #: (path, first line, last line) -> the text last returned for that window.
        self._last_reads: dict[tuple[Path, int, int], str] = {}
        # One AI turn may issue parallel tool calls, which the tool node runs on threads.
        self._lock = threading.Lock()

    def _notes(self, name: str) -> str:
        notes = {
            "read_file": (
                f" Shows your edits so far. Returns at most {self.MAX_READ_LINES} lines per call: read a"
                " large file in ranges around the lines the manifest lists. At most"
                f" {self.max_reads} reads per round: read what the failing tests and the manifest point"
                " to, then propose edits."
            ),
            "compute_diff": (
                " Edits accumulate in a working copy: old_string must match the file as your earlier"
                " edits left it, and read_file shows the result. An empty new_string deletes"
                " old_string. Prefer one edit per change."
            ),
        }
        return SCOPE_NOTE + notes.get(name, "")

    def _current(self, path: Path) -> str | None:
        if path in self._staged:
            return self._staged[path]
        return path.read_text(encoding="utf-8") if path.is_file() else None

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
                        f"The read budget of {self.max_reads} reads for this round is used up. Do not read"
                        " more: propose your edits now with compute_diff from what you have read."
                    ),
                }
            self.reads += 1
            staged = self._staged.get(resolved)
        if staged is None and not resolved.is_file():
            return filesystem.read_file(str(resolved))
        content = staged if staged is not None else resolved.read_text(encoding="utf-8", errors="replace")
        total = len(content.splitlines())
        first = max(1, start_line or 1)
        last = min(end_line or total, total, first + self.MAX_READ_LINES - 1)
        if staged is None:
            result = filesystem.read_file(str(resolved), first, last)
            if result.get("status") != "success":
                return result
        else:
            result = {**filesystem.read_text_lines(content, first, last), "file_path": str(resolved)}
        with self._lock:
            window = (resolved, first, last)
            if self._last_reads.get(window) == result["content"]:
                return {
                    "status": "success",
                    "file_path": str(resolved),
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
        with self._lock:
            content = self._current(resolved)
            if content is None:
                return {"status": "error", "reason": "file_not_found", "message": f"File not found: {file_path}"}
            result, merged = diff_tools.replace_once(
                content,
                old_string,
                new_string,
                str(resolved),
                not_found_hint=(
                    "Your earlier edits to this file already changed that text: read_file shows the"
                    " current version; match it exactly."
                    if resolved in self._staged
                    else "Re-read the file and match exactly."
                ),
            )
            if merged is not None and (error := _syntax_break(resolved, content, merged)):
                result = {"status": "error", "reason": "syntax_error", "message": error}
            elif merged is not None:
                self._staged[resolved] = merged
        if result.get("reason") == "old_string_not_found":
            if full_form:
                result = {
                    **result,
                    "reason": "original_content_not_found",
                    "message": "original_content must be the whole file or an exact excerpt of it; prefer old_string/new_string.",
                }
            elif (span := old_string.count("\n") + 1) > self.LARGE_EDIT_LINES:
                result["message"] += (
                    f" old_string spans {span} lines: copying that many exactly is error-prone. Make one "
                    f"compute_diff per change, at most {self.LARGE_EDIT_LINES} lines each."
                )
        return result

    def stage(self, file_path: str, content: str) -> bool:
        """Start the round with ``content`` for ``file_path`` (e.g. an earlier round's edits).

        False when the path lies outside the repository.
        """
        resolved = self.resolve(file_path)
        if resolved is None:
            return False
        with self._lock:
            self._staged[resolved] = content
        return True

    def added_undefined_names(self, original_root: Path | str | None = None) -> dict[str, dict[str, int]]:
        """Per edited Python file, the names its edits use that nothing defines (name -> line).

        Compared with the file in ``original_root`` (the tree before the migration), else on disk,
        so a name an earlier applied round left undefined still counts. Checked when a round ends,
        not per edit: a migration changes an import first and its uses after.
        """
        added: dict[str, dict[str, int]] = {}
        for file, content in self.changed_files().items():
            path = Path(file)
            if path.suffix != ".py":
                continue
            original = Path(original_root) / path.relative_to(self.root) if original_root else path
            before = _undefined_names(original.read_text(encoding="utf-8")) if original.is_file() else {}
            new = {name: line for name, line in _undefined_names(content).items() if name not in before}
            if new:
                added[file] = new
        return added

    def changed_files(self) -> dict[str, str]:
        """Staged content of every file that now differs from disk."""
        with self._lock:
            return {
                str(path): content
                for path, content in self._staged.items()
                if not path.is_file() or path.read_text(encoding="utf-8") != content
            }

    def tools(self, *names: str):
        """The fixer's tools: listing, budgeted windowed reads, working-copy edits, and read-only
        access to the installed target libraries when the run copied them out."""
        if names:
            return super().tools(*names)
        return [*super().tools("list_files", "read_file", "compute_diff"), *installed_package_tools(self.root)]
