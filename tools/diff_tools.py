import difflib
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from utils.agent_utils import tool_guard


_NO_NEWLINE_MARKER = "\\ No newline at end of file\n"


def _unified_diff_lines(original_content: str, modified_content: str, file_path: str) -> list[str]:
    """`difflib` lines with the marker `patch` needs after a last line that has no newline;
    without it the next diff line is glued onto that line and the hunk is malformed."""
    lines: list[str] = []
    for line in difflib.unified_diff(
        original_content.splitlines(keepends=True),
        modified_content.splitlines(keepends=True),
        fromfile=f"a/{file_path}",
        tofile=f"b/{file_path}",
    ):
        lines.append(line)
        if not line.endswith("\n"):
            lines[-1] += "\n"
            lines.append(_NO_NEWLINE_MARKER)
    return lines


def unified_diff_text(original_content: str, modified_content: str, file_path: str) -> str:
    """Unified diff of two versions of `file_path`, appliable with `patch`."""
    return "".join(_unified_diff_lines(original_content, modified_content, file_path))


def _build_unified_diff(
    original_content: str,
    modified_content: str,
    file_path: str,
) -> dict[str, Any]:
    diff_lines = _unified_diff_lines(original_content, modified_content, file_path)
    unified_diff = "".join(diff_lines)
    added = sum(
        1 for line in diff_lines if line.startswith("+") and not line.startswith("+++")
    )
    removed = sum(
        1 for line in diff_lines if line.startswith("-") and not line.startswith("---")
    )
    hunks = sum(1 for line in diff_lines if line.startswith("@@"))

    return {
        "unified_diff": unified_diff,
        "lines_added": added,
        "lines_removed": removed,
        "hunks": hunks,
        "has_changes": bool(diff_lines),
    }


def _first_difference(content: str, old_string: str) -> dict[str, Any] | None:
    """Where a multi-line ``old_string`` that starts like the file stops matching it."""
    wanted = old_string.splitlines()
    lines = content.splitlines()
    if len(wanted) < 2:
        return None
    best: tuple[int, int] | None = None  # (lines matched, start index)
    for start, line in enumerate(lines):
        if line != wanted[0]:
            continue
        matched = 0
        while matched < len(wanted) and start + matched < len(lines) and lines[start + matched] == wanted[matched]:
            matched += 1
        if best is None or matched > best[0]:
            best = (matched, start)
    if best is None or best[0] >= len(wanted):
        return None
    matched, start = best
    index = start + matched
    return {
        "line": index + 1,
        "file_has": lines[index] if index < len(lines) else "<end of file>",
        "old_string_has": wanted[matched],
    }


def _closest_line(content: str, old_string: str, min_ratio: float = 0.6) -> dict[str, Any] | None:
    """The line of ``content`` most similar to the first non-blank line of ``old_string``."""
    target = next((line for line in old_string.splitlines() if line.strip()), "")
    if not target:
        return None
    best: tuple[float, int, str] | None = None
    for number, line in enumerate(content.splitlines(), start=1):
        matcher = difflib.SequenceMatcher(None, target.strip(), line.strip())
        if matcher.real_quick_ratio() < min_ratio or matcher.quick_ratio() < min_ratio:
            continue
        ratio = matcher.ratio()
        if ratio >= min_ratio and (best is None or ratio > best[0]):
            best = (ratio, number, line)
    return None if best is None else {"line": best[1], "text": best[2]}


def replace_once(
    content: str,
    old_string: str,
    new_string: str,
    file_path: str,
    *,
    not_found_hint: str = "Re-read the file and match exactly.",
) -> tuple[dict[str, Any], str | None]:
    """Replace the single occurrence of ``old_string`` in ``content``.

    Returns the ``compute_diff`` result and the new content, or ``None`` when the
    edit is rejected (``reason`` says why).
    """

    def error(reason: str, message: str) -> tuple[dict[str, Any], None]:
        return {"status": "error", "reason": reason, "message": message, "file_path": file_path}, None

    if not old_string:
        return error(
            "invalid_args",
            "old_string is required; an empty new_string deletes it. To add code, put the existing line"
            " it goes after in old_string and start new_string with that same line.",
        )
    if old_string == new_string:
        return error("no_change", "old_string and new_string are identical.")
    occurrences = content.count(old_string)
    if occurrences == 0:
        # An empty new_string is in every text, so it cannot show the edit was made.
        if new_string and new_string in content:
            return error("already_applied", "old_string is absent and new_string is already present.")
        result, _ = error("old_string_not_found", f"old_string was not found. {not_found_hint}")
        difference = _first_difference(content, old_string)
        closest = None if difference else _closest_line(content, old_string)
        if difference is not None:
            result["first_difference"] = difference
            result["message"] += " first_difference is the first line where old_string stops matching the file."
        elif closest is not None:
            result["closest_line"] = closest
            result["message"] += " closest_line is the file line most like its first line; compare them character by character."
        return result, None
    if occurrences > 1:
        return error("ambiguous_old_string", f"old_string appears {occurrences} times; include more context.")

    merged = content.replace(old_string, new_string, 1)
    result = {
        "status": "success",
        "file_path": file_path,
        "old_string": old_string,
        "new_string": new_string,
        **_build_unified_diff(content, merged, file_path),
    }
    return result, merged


@tool_guard
def compute_diff(
    file_path: str,
    old_string: str = "",
    new_string: str = "",
    original_content: str = "",
    modified_content: str = "",
) -> dict:
    """
    Compute a unified diff for a file.

    **Partial edit (preferred for fixer):** pass ``file_path``, ``old_string``, and
    ``new_string``. The tool reads the file from disk, applies the replacement in
    memory, and diffs against the on-disk content (correct line numbers for ``patch``).

    **Full-file diff (legacy):** pass ``original_content``, ``modified_content``, and
    ``file_path`` (header only).

    Returns ``reason`` on error: ``file_not_found``, ``old_string_not_found``,
    ``already_applied``, ``ambiguous_old_string``, ``no_change``, ``invalid_args``.
    """
    # An empty new_string is a deletion; the text to replace is always needed.
    partial = bool(old_string or new_string)
    full = bool(original_content or modified_content)

    if partial and full:
        return {
            "status": "error",
            "reason": "invalid_args",
            "message": "Use either old_string/new_string or original_content/modified_content, not both.",
            "file_path": file_path,
        }

    if partial:
        path = Path(file_path)
        if not path.is_file():
            return {
                "status": "error",
                "reason": "file_not_found",
                "message": f"File not found: {file_path}",
            }
        result, _ = replace_once(path.read_text(encoding="utf-8"), old_string, new_string, file_path)
        return result

    if not original_content and not modified_content:
        return {
            "status": "error",
            "reason": "invalid_args",
            "message": "Provide old_string/new_string or original_content/modified_content.",
            "file_path": file_path,
        }

    diff = _build_unified_diff(original_content, modified_content, file_path)
    return {
        "status": "success",
        "file_path": file_path,
        **diff,
    }


def _with_crlf_body(unified_diff: str) -> str:
    """The diff with CRLF on its hunk lines, for a file that uses CRLF.

    Edits are made on the LF view `read_file` returns, so their diff is LF; `patch`
    rejects it against a CRLF file ("different line endings").
    """
    out: list[str] = []
    in_hunks = False
    for line in unified_diff.splitlines(keepends=True):
        in_hunks = in_hunks or line.startswith("@@")
        if in_hunks and not line.startswith(("@@", "\\")) and line.endswith("\n") and not line.endswith("\r\n"):
            line = line[:-1] + "\r\n"
        out.append(line)
    return "".join(out)


def _normalize_diff_headers(unified_diff: str, basename: str) -> str:
    """Rewrite diff paths to ``a/{basename}`` / ``b/{basename}`` for ``patch -p0``."""
    lines = unified_diff.splitlines(keepends=True)
    out: list[str] = []
    for line in lines:
        if line.startswith("--- "):
            out.append(f"--- a/{basename}\n")
        elif line.startswith("+++ "):
            out.append(f"+++ b/{basename}\n")
        else:
            out.append(line)
    return "".join(out)


@tool_guard
def apply_diff(
    file_path: str,
    unified_diff: str,
    source_repo_path: str,
) -> dict:
    """
    Apply a unified diff patch to a file in the target repository.
    Use this as an alternative to write_file when you want to apply
    a surgical diff rather than replace the entire file content.

    The target path must not be inside the source repository.

    Args:
        file_path: Absolute path to the file to patch (must be in target repo).
        unified_diff: A valid unified diff string in the format produced
            by compute_diff.
        source_repo_path: Absolute path to the source repository root.

    Returns:
        {
          "status": "success",
          "file_path": "/repo/target/src/client.py",
          "hunks_applied": 2
        }
    """
    path = Path(file_path).resolve()
    source_root = Path(source_repo_path).resolve()

    try:
        path.relative_to(source_root)
        return {
            "status": "error",
            "message": f"Refused to patch file in source repository: {file_path}",
        }
    except ValueError:
        pass

    if not path.exists():
        return {"status": "error", "message": f"File not found: {file_path}"}

    # Bytes, not text: a text round trip turns CRLF into LF and rewrites every line.
    backup = path.read_bytes()
    normalized_diff = _normalize_diff_headers(unified_diff, path.name)
    if b"\r\n" in backup:
        normalized_diff = _with_crlf_body(normalized_diff)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False, newline="") as tmp:
        tmp.write(normalized_diff)
        tmp_path = tmp.name

    try:
        result = subprocess.run(
            # No .rej or .orig files: a failed hunk must not leave debris in the target repo.
            ["patch", "--forward", "--no-backup-if-mismatch", "--reject-file=-", "-p0", str(path), tmp_path],
            capture_output=True,
            text=True,
        )
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    if result.returncode != 0:
        path.write_bytes(backup)
        detail = result.stderr.strip() or result.stdout.strip()
        return {
            "status": "error",
            "message": f"Patch failed: {detail}",
        }

    hunks_applied = sum(1 for line in unified_diff.splitlines() if line.startswith("@@"))
    return {
        "status": "success",
        "file_path": str(path),
        "hunks_applied": hunks_applied,
    }
