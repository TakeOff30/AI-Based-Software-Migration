from pathlib import Path
import json
import os
import ast
import re
import fnmatch
from utils.tool_guard import tool_guard


def _coerce_list(value) -> list[str] | None:
    """Normalise a tool argument that should be a list but may arrive as a
    JSON-encoded string (common with smaller LLMs).
    Also strips glob wildcards from extension entries so '*.py' becomes '.py'.
    """
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            value = [value]
    result = []
    for item in value:
        # normalise extension entries: '*.py' -> '.py', 'py' -> '.py'
        if re.match(r'^\*?\*?\.[a-zA-Z0-9]+$', item):
            item = item.lstrip('*')
            if not item.startswith('.'):
                item = '.' + item
        result.append(item)
    return result


def is_excluded(path: Path, root: Path, exclude_patterns: list[str]) -> bool:
    """
    Return True if the path matches any of the exclude patterns.

    fnmatch supports * and ** but treats **/ as requiring a literal separator
    before the next segment, so a pattern like "**/.venv/**" never matches
    ".venv/..." when .venv sits at the root of the scanned directory.
    The fix: for any pattern starting with **/, also try without that prefix.
    """
    rel = path.relative_to(root).as_posix()
    for pat in exclude_patterns:
        if fnmatch.fnmatch(rel, pat):
            return True
        # **/.venv/** won't match .venv/ at root — strip **/ and retry
        if pat.startswith('**/') and fnmatch.fnmatch(rel, pat[3:]):
            return True
    return False

@tool_guard
def list_files(
    directory: str,
    extensions: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
    recursive: bool = True,
) -> dict:
    """
    List all files in a directory, optionally filtered by extension and
    excluding paths that match any of the given glob patterns.

    Use this to understand the structure of a repository before reading
    individual files, or to find all Python files that may contain usages
    of a deprecated API.

    Args:
        directory: Absolute path to the directory to list.
        extensions: If provided, only include files with these extensions.
            Example: ['.py', '.pyi']. Include the leading dot.
        exclude_patterns: Glob patterns for paths to exclude.
            Example: ['**/test_*.py', '**/__pycache__/**', '**/migrations/**'].
        recursive: If True (default), walk all subdirectories.

    Returns:
        {
          "status": "success",
          "files": ["src/client.py", "src/models.py", ...],
          "total": 42,
          "directory": "/repo/target"
        }
    """

    extensions = _coerce_list(extensions)
    exclude_patterns = _coerce_list(exclude_patterns)

    root = Path(directory)
    if not root.exists():
        return {"status": "error", "message": f"Directory not found: {directory}"}
    if not root.is_dir():
        return {"status": "error", "message": f"Not a directory: {directory}"}

    pattern = "**/*" if recursive else "*"
    all_files = [p for p in root.glob(pattern) if p.is_file()]

    if extensions:
        all_files = [p for p in all_files if p.suffix in extensions]

    if exclude_patterns:
        
        all_files = [p for p in all_files if not is_excluded(p, root, exclude_patterns)]

    relative_paths = sorted(str(p.relative_to(root)) for p in all_files)
    return {
        "status": "success",
        "files": relative_paths,
        "total": len(relative_paths),
        "directory": str(root),
    }
    
@tool_guard
def read_file(
    file_path: str,
    start_line: int | None = None,
    end_line: int | None = None,
) -> dict:
    """
    Read the content of a source or target file, optionally returning only
    a specific line range. Use start_line and end_line to retrieve context
    around a known occurrence without loading the entire file.

    Line numbers are 1-indexed and both ends are inclusive.

    Args:
        file_path: Absolute path to the file.
        start_line: First line to return (1-indexed). If None, starts from line 1.
        end_line: Last line to return (inclusive). If None, reads to end of file.

    Returns:
        {
          "status": "success",
          "content": "import pandas as pd\n...",
          "total_lines": 127,
          "returned_lines": "1-127",
          "file_path": "/repo/target/src/client.py"
        }
    """
    path = Path(file_path)
    if not path.exists():
        return {
            "status": "error",
            "message": f"File not found: {file_path}"
        }
    if not path.is_file():
        return {
            "status": "error",
            "message": f"Not a file: {file_path}"
        }
        
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    total_lines = len(lines)

    start = (start_line - 1) if start_line else 0
    end = min(total_lines, end_line) if end_line else total_lines
    
    content = "".join(lines[start:end])
    return {
        "status": "success",
        "content": content,
        "total_lines": total_lines,
        "returned_lines": f"{start + 1}-{end}",
        "file_path": str(path),
    }
    
@tool_guard
def grep_pattern(
    pattern: str,
    directory: str,
    file_extensions: list[str] | None = None,
    context_lines: int = 3,
    max_results: int = 200,
) -> dict:
    """
    Search for a regex pattern across all files in a directory and return
    each matching line with surrounding context.

    Use this to find all usages of a deprecated API call across the codebase.
    For example, to find all uses of 'DataFrame.append', search for
    '[.]append[(]' in .py files.

    Args:
        pattern: Python regex pattern to search for.
        directory: Absolute path to the directory to search.
        file_extensions: Only search files with these extensions. Default ['.py'].
        context_lines: Number of lines of context to return above and below
            each match. Default 3.
        max_results: Maximum total matches to return. Prevents overwhelming
            the context window on large codebases. Default 200.

    Returns:
        {
          "status": "success",
          "matches": [
            {
              "file_path": "src/client.py",
              "line_number": 42,
              "line_content": "    result = df.append(new_row, ignore_index=True)",
              "context_before": ["    # append the row", "    new_row = {...}"],
              "context_after": ["    return result"]
            },
            ...
          ],
          "total_matches": 7,
          "truncated": false
        }
    """
    
    directory_listing = list_files(directory, file_extensions)
    
    if directory_listing.get("status") != "success":
        return directory_listing
    
    relative_paths = directory_listing["files"]
    matches = []
    total_matches = 0
    truncated = False
    root = Path(directory)
    
    try:
        compiled_regex = re.compile(pattern)
    except re.error as e:
        return {"status": "error", "message": f"Invalid regex pattern: {e}"}
    
    for relative_path in relative_paths:
        if truncated:
            break
        abs_path = root / relative_path
        lines = abs_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        for line_number, line in enumerate(lines):
            if total_matches >= max_results:
                truncated = True
                break
            if compiled_regex.search(line):
                total_matches += 1
                context_before = lines[max(0, line_number - context_lines):line_number]
                context_after = lines[line_number + 1:min(line_number + 1 + context_lines, len(lines))]
                match = {
                    "file_path": relative_path,
                    "line_number": line_number,
                    "line_content": line,
                    "context_before": context_before,
                    "context_after": context_after
                }
                matches.append(match)
    return {
        "status": "success",
        "matches": matches,
        "total_matches": total_matches,
        "truncated": truncated
    }
                
@tool_guard
def get_imports(file_path: str) -> dict:
    """
    Extract all import statements from a Python file, returning both the
    raw import lines and a structured list of imported package names.

    Use this to quickly determine whether a file uses a package from the
    SBOM diff before doing a full grep, avoiding unnecessary file reads.

    Args:
        file_path: Absolute path to a Python source file.

    Returns:
        {
          "status": "success",
          "imports": [
            {"statement": "import pandas as pd", "packages": ["pandas"]},
            {"statement": "from requests import Session", "packages": ["requests"]},
          ],
          "packages": ["pandas", "requests"],
          "file_path": "/repo/target/src/client.py"
        }
    """
    path = Path(file_path)
    if not path.exists():
        return {"status": "error", "message": f"File not found: {file_path}"}

    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source)
    except SyntaxError as e:
        return {"status": "error", "message": f"Syntax error in {file_path}: {e}"}

    imports = []
    packages = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                packages.add(top)
                imports.append({
                    "statement": f"import {alias.name}"
                                 + (f" as {alias.asname}" if alias.asname else ""),
                    "packages": [top],
                })
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                top = node.module.split(".")[0]
                packages.add(top)
                names = ", ".join(
                    a.name + (f" as {a.asname}" if a.asname else "")
                    for a in node.names
                )
                imports.append({
                    "statement": f"from {node.module} import {names}",
                    "packages": [top],
                })

    return {
        "status": "success",
        "imports": imports,
        "packages": sorted(packages),
        "file_path": str(path),
    }

@tool_guard
def parse_ast_calls(
    file_path: str,
    target_attribute: str,
) -> dict:
    """
    Use Python's AST to find all call sites of a specific method or
    attribute access in a file. More precise than grep because it
    understands Python syntax and avoids false positives in comments
    and string literals.

    Use this when grep produces too many false positives, for example
    when the pattern also appears in docstrings or test fixtures.

    Args:
        file_path: Absolute path to a Python source file.
        target_attribute: The attribute or method name to search for.
            Example: 'append' finds all .append() calls.
            Example: 'DataFrame' finds all uses of the DataFrame name.

    Returns:
        {
          "status": "success",
          "call_sites": [
            {
              "line": 42,
              "col": 15,
              "expression": "df.append(new_row, ignore_index=True)",
              "caller_type": "attribute_call"
            },
            ...
          ],
          "total": 3,
          "file_path": "/repo/target/src/client.py"
        }
    """
    path = Path(file_path)
    if not path.exists():
        return {"status": "error", "message": f"File not found: {file_path}"}

    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source)
    except SyntaxError as e:
        return {"status": "error", "message": f"Syntax error in {file_path}: {e}"}
    
    code_lines = source.splitlines()
    calls = []
    
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == target_attribute:
                line_idx = node.lineno - 1
                call = {
                    "line": node.lineno,
                    "col": node.col_offset,
                    "expression": code_lines[line_idx].strip() if line_idx < len(code_lines) else "",
                    "caller_type": "attribute_call",
                }
                calls.append(call)
            elif isinstance(node.func, ast.Name) and node.func.id == target_attribute:
                line_idx = node.lineno - 1
                call = {
                    "line": node.lineno,
                    "col": node.col_offset,
                    "expression": code_lines[line_idx].strip() if line_idx < len(code_lines) else "",
                    "caller_type": "name_call",
                }
                calls.append(call)

    return {
        "status": "success",
        "call_sites": calls,
        "total": len(calls),
        "file_path": str(path),
    }
                