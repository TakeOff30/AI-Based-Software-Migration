import difflib
import subprocess
import tempfile
from pathlib import Path
from utils.agent_utils import tool_guard
from utils.source_paths import is_test_path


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
    # Split without keepends and re-join with explicit newlines. Keeping the line
    # endings meant that content without a trailing newline produced a diff whose
    # `-` and `+` lines ran together on one line — `patch` rejects that as
    # "malformed patch at line 3", and the migrator hits it whenever it passes a
    # single line rather than a whole file.
    display_path = file_path.lstrip("/")
    diff_lines = list(difflib.unified_diff(
        original_content.splitlines(),
        modified_content.splitlines(),
        fromfile=f"a/{display_path}",
        tofile=f"b/{display_path}",
        lineterm="",
    ))

    unified_diff = "\n".join(diff_lines) + "\n" if diff_lines else ""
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
    
    
def _run_patch(target: Path, unified_diff: str) -> str | None:
    """Run GNU patch on ``target``; return its diagnostics on failure, else None."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
        tmp.write(unified_diff)
        tmp_path = tmp.name
    try:
        result = subprocess.run(
            ["patch", "--forward", "-p1", str(target), tmp_path],
            capture_output=True,
            text=True,
        )
    finally:
        Path(tmp_path).unlink(missing_ok=True)
    if result.returncode == 0:
        return None
    # patch reports "Hunk #1 FAILED" on stdout, not stderr.
    return " ".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())


def _patch_file(path: Path, unified_diff: str) -> str | None:
    """Apply an LF unified diff to ``path``, honouring CRLF files.

    The model reads files through universal newlines and diffs LF text, so a CRLF
    file never matches the hunks. Patch an LF copy instead and write it back in
    the file's own convention, so the repository keeps consistent line endings.
    """
    raw = path.read_bytes()
    if b"\r\n" not in raw:
        return _run_patch(path, unified_diff)

    with tempfile.TemporaryDirectory() as workdir:
        lf_copy = Path(workdir) / path.name
        lf_copy.write_bytes(raw.replace(b"\r\n", b"\n"))
        error = _run_patch(lf_copy, unified_diff)
        if error is not None:
            return error
        path.write_bytes(lf_copy.read_bytes().replace(b"\n", b"\r\n"))
    return None


@tool_guard
def apply_diff(
    file_path: str,
    unified_diff: str,
    source_repo_path: str,
    ecosystem: str = "pypi",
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
        ecosystem: "pypi" or "maven"; selects the test-file naming rule.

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

    if is_test_path(path.name, ecosystem):
        return {
            "status": "error",
            "message": f"Refused to patch test file: {file_path}",
        }
        
    if not path.exists():
        return {"status": "error", "message": f"File not found: {file_path}"}

    error = _patch_file(path, unified_diff)
    if error is not None:
        return {"status": "error", "message": f"Patch failed: {error}"}

    hunks_applied = sum(1 for line in unified_diff.splitlines() if line.startswith("@@"))
    return {
        "status": "success",
        "file_path": str(path),
        "hunks_applied": hunks_applied,
    }
