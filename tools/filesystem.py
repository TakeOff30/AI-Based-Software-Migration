from pathlib import Path
import ast
import re
import fnmatch
from utils.agent_utils import tool_guard

#: Text `read_file` returns per call (~25k tokens); longer ranges are cut at a whole line.
READ_FILE_MAX_CHARS = 100_000
_BINARY_SNIFF_BYTES = 8192


def _is_binary(path: Path) -> bool:
    """A NUL byte near the start, as git decides; decoded as text a SQLite file gave ~208k tokens."""
    with path.open("rb") as handle:
        return b"\0" in handle.read(_BINARY_SNIFF_BYTES)


def _normalize_file_extensions(file_extensions: list[str] | None) -> set[str] | None:
    """Accept ``py`` or ``.py``; compare against ``Path.suffix`` (always dotted)."""
    if not file_extensions:
        return None
    normalized: set[str] = set()
    for ext in file_extensions:
        if not ext:
            continue
        normalized.add(ext if ext.startswith(".") else f".{ext}")
    return normalized or None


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
) -> dict:
    """List one directory level; subdirectory names end with ``/``."""

    root = Path(directory)
    if not root.exists():
        return {"status": "error", "message": f"Directory not found: {directory}"}
    if not root.is_dir():
        return {"status": "error", "message": f"Not a directory: {directory}"}

    entries = list(root.glob("*"))
    files = sorted(str(p.relative_to(root)) for p in entries if p.is_file())
    directories = sorted(str(p.relative_to(root)) + "/" for p in entries if p.is_dir())

    return {
        "status": "success",
        "files": files,
        "directories": directories,
        "total": len(files) + len(directories),
        "directory": str(root),
    }
    
@tool_guard
def read_file(
    file_path: str,
    start_line: int | None = None,
    end_line: int | None = None,
) -> dict:
    """Read a file; ``start_line`` / ``end_line`` are 1-based inclusive ranges."""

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
    if _is_binary(path):
        return {
            "status": "error",
            "reason": "binary_file",
            "message": f"{file_path} is a binary file and cannot be read as text.",
        }

    text = path.read_text(encoding="utf-8", errors="replace")
    return {**read_text_lines(text, start_line, end_line), "file_path": str(path)}


def render_read(result: dict) -> dict | str:
    """A successful read as plain text for a model; any other result unchanged.

    The model quotes this text back as ``old_string``. As JSON every quote and newline arrives
    escaped, and Nemotron sent the escapes back: 40 of 67 edits on nanobot missed.
    """
    if result.get("status") != "success" or "content" not in result:
        return result
    header = f"{result.get('file_path', '')} lines {result['returned_lines']} of {result['total_lines']}"
    notes = [result[key] for key in ("note", "message") if result.get(key)]
    return "\n".join([header, *notes]) + "\n\n" + result["content"]


def read_text_lines(text: str, start_line: int | None = None, end_line: int | None = None) -> dict:
    """The ``read_file`` answer for ``text``: a 1-based inclusive line range, capped at whole lines."""
    lines = text.splitlines(keepends=True)
    total_lines = len(lines)

    start = (start_line - 1) if start_line else 0
    end = min(total_lines, end_line) if end_line else total_lines

    kept, size = start, 0
    while kept < end and size + len(lines[kept]) <= READ_FILE_MAX_CHARS:
        size += len(lines[kept])
        kept += 1
    truncated = kept < end
    if kept == start and truncated:
        content = lines[start][:READ_FILE_MAX_CHARS]
        kept = start + 1
    else:
        content = "".join(lines[start:kept])
    result = {
        "status": "success",
        "content": content,
        "total_lines": total_lines,
        "returned_lines": f"{start + 1}-{kept}",
        "truncated": truncated,
    }
    if truncated:
        result["message"] = (
            f"Output capped at {READ_FILE_MAX_CHARS} characters; continue with "
            f"start_line={kept + 1} and an end_line."
        )
    return result
    
@tool_guard
def grep_pattern(
    pattern: str,
    directory: str,
    file_extensions: list[str] = [],
    context_lines: int = 3,
    max_results: int = 200,
) -> dict:
    """Regex search under ``directory``; each match uses 1-based ``line_number``."""

    root = Path(directory)
    if not root.exists():
        return {"status": "error", "message": f"Directory not found: {directory}"}
    if not root.is_dir():
        return {"status": "error", "message": f"Not a directory: {directory}"}

    extensions = _normalize_file_extensions(file_extensions)
    candidate_paths = [p for p in root.rglob("*") if p.is_file() and not _is_binary(p)]
    if extensions:
        candidate_paths = [p for p in candidate_paths if p.suffix in extensions]

    matches = []
    total_matches = 0
    truncated = False

    try:
        compiled_regex = re.compile(pattern)
    except re.error as e:
        return {"status": "error", "message": f"Invalid regex pattern: {e}"}

    for abs_path in candidate_paths:
        if truncated:
            break
        relative_path = str(abs_path.relative_to(root))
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
                    "line_number": line_number + 1,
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
    """List import statements and top-level package names for a Python file."""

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
    """Find call sites named ``target_attribute`` (attribute or bare name calls)."""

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
                