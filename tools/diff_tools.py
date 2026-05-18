import difflib
import subprocess
import tempfile
from pathlib import Path
from utils.agent_utils import tool_guard


@tool_guard
def compute_diff(
    original_content: str,
    modified_content: str,
    file_path: str,
) -> dict:
    """
    Compute a unified diff between the original and modified content of
    a file. Returns both a human-readable unified diff string and a
    summary of the changes.

    Use this after generating the modified version of a file to produce
    the FilePatch.unified_diff field before writing.

    Args:
        original_content: The original file content (before migration).
        modified_content: The modified file content (after migration).
        file_path: The file path to use in the diff header (display only).

    Returns:
        {
          "status": "success",
          "file_path": "src/client.py",
          "unified_diff": "--- a/src/client.py\n+++ b/src/client.py\n...",
          "lines_added": 3,
          "lines_removed": 2,
          "hunks": 1,
          "has_changes": true
        }
    """
    original_lines = original_content.splitlines(keepends=True)
    modified_lines = modified_content.splitlines(keepends=True)
    
    diff_lines = list(difflib.unified_diff(
        original_lines,
        modified_lines,
        fromfile=f"a/{file_path}",
        tofile=f"b/{file_path}",
    ))

    unified_diff = "".join(diff_lines)
    added = sum(1 for l in diff_lines if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff_lines if l.startswith("-") and not l.startswith("---"))
    hunks = sum(1 for l in diff_lines if l.startswith("@@"))

    
    return {
        "status": "success",
        "file_path": file_path,
        "unified_diff": unified_diff,
        "lines_added": added,
        "lines_removed": removed,
        "hunks": hunks,
        "has_changes": bool(diff_lines),
    }
    
    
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

    Applies the same safety guards as write_file: the target path must
    not be inside the source repository and must not be a test file.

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

    if path.name.startswith("test_") or path.name.endswith("_test.py"):
        return {
            "status": "error",
            "message": f"Refused to patch test file: {file_path}",
        }
        
    if not path.exists():
        return {"status": "error", "message": f"File not found: {file_path}"}

    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
        tmp.write(unified_diff)
        tmp_path = tmp.name

    try:
        result = subprocess.run(
            ["patch", "--forward", "-p1", str(path), tmp_path],
            capture_output=True,
            text=True,
        )
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    if result.returncode != 0:
        return {
            "status": "error",
            "message": f"Patch failed: {result.stderr.strip()}",
        }

    hunks_applied = sum(1 for line in unified_diff.splitlines() if line.startswith("@@"))
    return {
        "status": "success",
        "file_path": str(path),
        "hunks_applied": hunks_applied,
    }
