from pathlib import Path
import shutil
from utils.agent_utils import tool_guard
from utils.source_paths import is_git_path, is_test_path


@tool_guard
def write_file(
    file_path: str,
    content: str,
    source_repo_path: str,
) -> dict:
    """
    Write content to a file in the target repository, creating parent
    directories if they do not exist.

    This tool enforces two safety guards:
    1. It will refuse to write to any path inside the source repository.
    2. It will refuse to write to any test file (``utils.source_paths.is_test_path``) or inside ``.git``.

    Always pass the full absolute path to file_path. Use read_file first
    to verify the current content before overwriting.

    Args:
        file_path: Absolute path to the file to write.
        content: Full new content of the file. This replaces the existing
            content entirely — it is not appended.
        source_repo_path: Absolute path to the source repository root.
            Used to enforce the read-only guard on the source repo.

    Returns:
        {
          "status": "success",
          "file_path": "/repo/target/src/client.py",
          "bytes_written": 2048
        }
    """
    path = Path(file_path).resolve()
    source_root = Path(source_repo_path).resolve()
    
    try:
        path.relative_to(source_root)
        return {
            "status": "error",
            "message": (
                f"Refused to write {file_path}: path is inside the source repository "
                f"({source_repo_path}). The source repo is read-only. "
                "Write only to the target repository."
            ),
        }
    except ValueError:
        pass
        
    if is_git_path(path):
        return {"status": "error", "message": f"Refused to write {file_path}: .git is never written."}

    if is_test_path(path.name):
        return {
            "status": "error",
            "message": (
                f"Refused to write {file_path}: writing to test files is forbidden. "
                "Fix the source code, not the tests."
            ),
        }
    
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode("utf-8")
    path.write_bytes(encoded)
    
    return {
        "status": "success",
        "file_path": str(path),
        "bytes_written": len(encoded),
    }
    
@tool_guard
def copy_file(
    source_path: str,
    destination_path: str,
    source_repo_path: str,
) -> dict:
    """
    Copy a file from the source repository to the corresponding location
    in the target repository without modification.

    Use this for files that do not require any migration changes — for
    example, configuration files, assets, or modules that do not import
    any of the packages in the SBOM diff.

    Args:
        source_path: Absolute path of the file to copy (must be in source repo).
        destination_path: Absolute path of the destination (must be in target repo).
        source_repo_path: Absolute path to the source repository root.
            Used to verify that source_path is inside the source repo.

    Returns:
        {
          "status": "success",
          "source_path": "/repo/source/src/utils.py",
          "destination_path": "/repo/target/src/utils.py",
          "bytes_copied": 1024
        }
    """
    src = Path(source_path).resolve()
    dst = Path(destination_path).resolve()
    source_root = Path(source_repo_path).resolve()
    
    try:
        dst.relative_to(source_root)
        return {
            "status": "error",
            "message": (
                f"Refused to write {destination_path}: path is inside the source repository "
                f"({source_repo_path}). The source repo is read-only. "
                "Write only to the target repository."
            ),
        }
    except ValueError:
        pass
    
    if not src.exists():
        return {"status": "error", "message": f"Source file not found: {source_path}"}
    
    if is_git_path(dst):
        return {"status": "error", "message": f"Refused to copy to {destination_path}: .git is never written."}

    if is_test_path(dst.name):
        return {
            "status": "error",
            "message": f"Refused to copy to test file destination: {destination_path}",
        }
    
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)

    return {
        "status": "success",
        "source_path": str(src),
        "destination_path": str(dst),
        "bytes_copied": dst.stat().st_size,
    }


@tool_guard
def ensure_directory(directory_path: str) -> dict:
    """
    Create a directory and all intermediate parent directories if they do
    not already exist. Safe to call when the directory already exists.

    Use this before writing files to a new subdirectory in the target
    repository, for example when the migration introduces a new package.

    Args:
        directory_path: Absolute path to the directory to create.

    Returns:
        {
          "status": "success",
          "directory": "/repo/target/src/new_package",
          "created": true
        }
    """
    path = Path(directory_path).resolve()
    already_existed = path.exists()
    path.mkdir(parents=True, exist_ok=True)
    return {
        "status": "success",
        "directory": str(path),
        "created": not already_existed,
    }
