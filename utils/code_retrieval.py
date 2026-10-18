"""Turn CodeQL usage rows into a validated `OccurrenceManifest`.

Limits load from optional ``[code_retrieval]`` in ``pipeline.toml`` (repo root).
"""

from __future__ import annotations

import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from models import CodeOccurrence
from utils.source_paths import is_production_source_file, is_test_source_file

logger = logging.getLogger(__name__)

_PIPELINE_TOML = Path(__file__).resolve().parent.parent / "pipeline.toml"


#: PyPI distribution name -> importable module root, for the cases where they differ.
#: Keys are canonical (see `_canonical_distribution`); without them CodeQL matches
#: nothing and the retriever silently reports zero occurrences.
IMPORT_NAME_OVERRIDES: dict[str, str] = {
    # Stopgap: the pipeline reads the real roots from the installed distribution
    # (tools/target_inspection.py); this covers the CodeQL scan and runs without that inspection.
    "any-llm-sdk": "any_llm",
    "attrs": "attr",
    "ax-platform": "ax",
    "beautifulsoup4": "bs4",
    "discord-py": "discord",
    "github3-py": "github3",
    "msgpack-python": "msgpack",
    "mysqlclient": "MySQLdb",
    "opencv-python": "cv2",
    "pillow": "PIL",
    "protobuf": "google.protobuf",
    "pycryptodome": "Crypto",
    "pyjwt": "jwt",
    "pyopenssl": "OpenSSL",
    "pyspellchecker": "spellchecker",
    "python-dateutil": "dateutil",
    "python-docx": "docx",
    "python-magic": "magic",
    "python-swiftclient": "swiftclient",
    "pyyaml": "yaml",
    "scikit-learn": "sklearn",
}



@dataclass(frozen=True)
class CodeRetrievalLimits:
    """Context window per occurrence and caps on manifest size."""

    context_lines: int = 3

    # Safety bounds for pathological repos. The migrator prompt aggregates rows per
    # (file, member), so prompt size no longer depends on the row count directly.
    max_occurrences_per_file: int = 100
    max_occurrences: int = 1500


def merge_code_retrieval_limits(
    overrides: Mapping[str, Any] | None,
) -> CodeRetrievalLimits:
    """Apply overrides; unknown keys filtered out, known fields coerced to ``int``."""
    base = CodeRetrievalLimits()
    if not overrides:
        return base

    valid = CodeRetrievalLimits.__dataclass_fields__
    updates: dict[str, Any] = {}
    for key, raw in overrides.items():
        if key not in valid:
            continue
        try:
            updates[key] = int(raw)
        except (TypeError, ValueError):
            continue
    return CodeRetrievalLimits(**{**base.__dict__, **updates})


def load_code_retrieval_limits() -> CodeRetrievalLimits:
    if not _PIPELINE_TOML.exists():
        return CodeRetrievalLimits()

    with _PIPELINE_TOML.open("rb") as handle:
        data = tomllib.load(handle)

    section = data.get("code_retrieval")
    return merge_code_retrieval_limits(section if isinstance(section, dict) else None)


def _canonical_distribution(distribution: str) -> str:
    """PyPI canonical form, matching `evaluation.sbom_adapter._normalize_pypi_name`."""
    return distribution.strip().lower().replace("_", "-").replace(".", "-")


def naive_import_name(distribution: str) -> str:
    """The import name a reader guesses from the distribution name: `any-llm-sdk` -> `any_llm_sdk`."""
    return _canonical_distribution(distribution).replace("-", "_")


def import_name_for(distribution: str) -> str:
    """Module root to feed `API::moduleImport` for a PyPI distribution name."""
    return IMPORT_NAME_OVERRIDES.get(_canonical_distribution(distribution)) or naive_import_name(distribution)


_DISTRIBUTION_FOR_IMPORT = {module: distribution for distribution, module in IMPORT_NAME_OVERRIDES.items()}


def distribution_for(import_root: str) -> str:
    """PyPI distribution (canonical form) that provides a top-level module; inverse of `import_name_for`."""
    return _DISTRIBUTION_FOR_IMPORT.get(import_root) or _canonical_distribution(import_root)


_RE_API_PATH_STEP = re.compile(r'(?:moduleImport|getMember)\("([^"]*)"\)')


def dotted_api_path(codeql_path: str | None) -> str | None:
    """`moduleImport("a").getMember("b").getReturn().getMember("c")` -> `a.b.c`.

    Flow steps (`getReturn`, `getASubclass`, `getInstance`, ...) carry no name and
    are dropped; what remains is the qualified name the API surface is keyed by.
    """
    if not codeql_path:
        return None
    parts = _RE_API_PATH_STEP.findall(codeql_path)
    return ".".join(parts) if parts else None


class PrefixSelector:
    """Turns `scan_prefixes` into CodeQL query roots and matches each row to its entry.

    Python queries start at an import root, so a dotted entry such as `OpenSSL.crypto`
    queries `OpenSSL` and keeps only rows whose API path lies under `OpenSSL.crypto`;
    `OpenSSL.SSL` is left out. Java prefixes are package prefixes the query matches
    directly, so every row belongs to the entry it was queried for.
    """

    def __init__(self, prefixes: Iterable[str], ecosystem: str) -> None:
        self._entries = list(prefixes)
        self._by_api_path = ecosystem == "pypi"
        roots = [entry.split(".")[0] for entry in self._entries] if self._by_api_path else self._entries
        self.query_roots = list(dict.fromkeys(roots))

    def match(self, row: Mapping[str, str], root: str) -> str | None:
        """The entry `row` (queried under `root`) belongs to, or None to drop it."""
        if not self._by_api_path:
            return root
        path = dotted_api_path(row.get("apiPath")) or root
        for entry in self._entries:
            if entry == root and "." not in entry:
                return entry
            if path == entry or path.startswith(entry + "."):
                return entry
        return None


def is_production_python_file(path: Path) -> bool:
    return is_production_source_file(path, "pypi")


def _read_lines(path: Path, cache: dict[Path, list[str] | None]) -> list[str] | None:
    if path not in cache:
        try:
            cache[path] = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            logger.warning("Cannot read %s: %s", path, exc)
            cache[path] = None
    return cache[path]


def occurrence_from_row(
    row: Mapping[str, str],
    *,
    package_name: str,
    target_root: Path,
    limits: CodeRetrievalLimits,
    file_cache: dict[Path, list[str] | None],
    ecosystem: str = "pypi",
    include_tests: bool = False,
) -> CodeOccurrence | None:
    """Map one CodeQL row to a `CodeOccurrence`, or `None` if it is not migratable.

    Rows in test source files are kept only with `include_tests`; the caller
    separates them from production rows.
    """
    raw_path = row.get("filePath")
    if not raw_path:
        return None

    path = Path(raw_path).resolve()
    try:
        relative = path.relative_to(target_root)
    except ValueError:
        return None

    if not (
        is_production_source_file(relative, ecosystem)
        or (include_tests and is_test_source_file(relative, ecosystem))
    ):
        return None

    try:
        line_start = int(row["startLine"])
        line_end = max(line_start, int(row["endLine"]))
    except (KeyError, TypeError, ValueError):
        return None

    lines = _read_lines(path, file_cache)
    if lines is None or not 1 <= line_start <= len(lines):
        return None

    context = limits.context_lines
    before = "\n".join(lines[max(0, line_start - 1 - context) : line_start - 1])
    after = "\n".join(lines[line_end : line_end + context])

    return CodeOccurrence(
        file_path=str(path),
        line_start=line_start,
        line_end=min(line_end, len(lines)),
        snippet="\n".join(lines[line_start - 1 : line_end]),
        package_name=package_name,
        api_call=str(row.get("memberName") or ""),
        context_before=before or None,
        context_after=after or None,
        api_path=dotted_api_path(row.get("apiPath")),
    )


def _member_position(occurrence: CodeOccurrence) -> int:
    """Where the member name sits in its statement; deeper members sit further right."""
    return occurrence.snippet.rfind(occurrence.api_call)


def dedupe_and_cap(
    occurrences: Iterable[CodeOccurrence],
    limits: CodeRetrievalLimits,
) -> tuple[list[CodeOccurrence], int]:
    """Collapse rows per location to the most specific member, order, cap; report drops.

    The any-depth query yields one row per API-graph node on a statement
    (`sync` and `ModbusTcpClient` for one import line); the deepest member is the
    one the migrator needs, and it is the one appearing furthest right.
    """
    by_location: dict[tuple, CodeOccurrence] = {}
    collapsed = 0
    for occurrence in occurrences:
        key = (
            occurrence.file_path,
            occurrence.line_start,
            occurrence.line_end,
            occurrence.package_name,
        )
        current = by_location.get(key)
        if current is None:
            by_location[key] = occurrence
            continue
        collapsed += 1
        if _member_position(occurrence) > _member_position(current):
            by_location[key] = occurrence

    ordered = sorted(
        by_location.values(),
        key=lambda o: (o.file_path, o.line_start, o.api_call),
    )

    # Both caps pick round-robin so that a rare member deep in a file, or a file
    # late in path order, survives ahead of the thirteenth use of a common one.
    per_file_kept = [
        _round_robin(_group_by(rows, key=lambda o: o.api_call), limits.max_occurrences_per_file)
        for rows in _group_by(ordered, key=lambda o: o.file_path)
    ]
    kept = _round_robin(per_file_kept, limits.max_occurrences)
    kept.sort(key=lambda o: (o.file_path, o.line_start, o.api_call))

    return kept, len(ordered) - len(kept)


def _group_by(rows: Iterable[CodeOccurrence], *, key) -> list[list[CodeOccurrence]]:
    """Groups in order of first appearance; each group keeps the input order."""
    groups: dict[Any, list[CodeOccurrence]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    return list(groups.values())


def _round_robin(groups: list[list[CodeOccurrence]], cap: int) -> list[CodeOccurrence]:
    """Take one row from each group per round until ``cap`` rows are picked."""
    picked: list[CodeOccurrence] = []
    depth = 0
    while len(picked) < cap and any(depth < len(group) for group in groups):
        for group in groups:
            if depth < len(group):
                picked.append(group[depth])
                if len(picked) >= cap:
                    break
        depth += 1
    return picked


def build_search_summary(
    *,
    target_root: Path,
    hits_per_package: Mapping[str, int],
    raw_rows: int,
    kept: int,
    files: int,
    dropped: int,
    failed_packages: Iterable[str],
) -> str:
    """Deterministic prose for `OccurrenceManifest.search_summary`."""
    if hits_per_package:
        scanned = ", ".join(
            f"{package}={count}" for package, count in sorted(hits_per_package.items())
        )
    else:
        scanned = "none"

    parts = [
        f"CodeQL scan of {target_root}.",
        f"Packages: {scanned}.",
        f"Rows: {raw_rows} raw -> {kept} occurrences across {files} files "
        f"({dropped} dropped as duplicate, out-of-repo, test or capped).",
    ]

    failures = sorted(failed_packages)
    if failures:
        parts.append(f"Query failures: {', '.join(failures)}.")

    return " ".join(parts)
