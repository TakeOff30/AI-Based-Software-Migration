import difflib
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from utils.agent_utils import tool_guard


def _build_unified_diff(
    original_content: str,
    modified_content: str,
    file_path: str,
) -> dict[str, Any]:
    original_lines = original_content.splitlines(keepends=True)
    modified_lines = modified_content.splitlines(keepends=True)

    diff_lines = list(
        difflib.unified_diff(
            original_lines,
            modified_lines,
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
        )
    )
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
        if not old_string or not new_string:
            return {
                "status": "error",
                "reason": "invalid_args",
                "message": "Both old_string and new_string are required for a partial edit.",
                "file_path": file_path,
            }
        if old_string == new_string:
            return {
                "status": "error",
                "reason": "no_change",
                "message": "old_string and new_string are identical.",
                "file_path": file_path,
            }

        path = Path(file_path)
        if not path.is_file():
            return {
                "status": "error",
                "reason": "file_not_found",
                "message": f"File not found: {file_path}",
            }

        baseline = path.read_text(encoding="utf-8")
        occurrences = baseline.count(old_string)
        if occurrences == 0:
            if new_string in baseline:
                return {
                    "status": "error",
                    "reason": "already_applied",
                    "message": "old_string is absent and new_string is already present.",
                    "file_path": file_path,
                }
            return {
                "status": "error",
                "reason": "old_string_not_found",
                "message": "old_string was not found. Re-read the file and match exactly.",
                "file_path": file_path,
            }
        if occurrences > 1:
            return {
                "status": "error",
                "reason": "ambiguous_old_string",
                "message": f"old_string appears {occurrences} times; include more context.",
                "file_path": file_path,
            }

        merged = baseline.replace(old_string, new_string, 1)
        diff = _build_unified_diff(baseline, merged, file_path)
        return {
            "status": "success",
            "file_path": file_path,
            "old_string": old_string,
            "new_string": new_string,
            **diff,
        }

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


def _normalize_line_endings(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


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

    backup = path.read_text(encoding="utf-8")
    normalized_diff = _normalize_diff_headers(unified_diff, path.name)

    def _attempt_patch(*, normalize_endings: bool) -> subprocess.CompletedProcess[str]:
        if normalize_endings:
            path.write_text(_normalize_line_endings(backup), encoding="utf-8", newline="\n")
            patch_text = _normalize_line_endings(normalized_diff)
        else:
            path.write_text(backup, encoding="utf-8")
            patch_text = normalized_diff

        with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
            tmp.write(patch_text)
            tmp_path = tmp.name

        try:
            return subprocess.run(
                ["patch", "--forward", "-p0", str(path), tmp_path],
                capture_output=True,
                text=True,
            )
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    result = _attempt_patch(normalize_endings=False)
    detail = result.stderr.strip() or result.stdout.strip()
    if result.returncode != 0 and "line ending" in detail.lower():
        result = _attempt_patch(normalize_endings=True)
        detail = result.stderr.strip() or result.stdout.strip()

    if result.returncode != 0:
        path.write_text(backup, encoding="utf-8")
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
