"""Turn CodeQL usage rows into a validated `OccurrenceManifest`.

Limits load from optional ``[code_retrieval]`` in ``pipeline.toml`` (repo root).
"""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from models import CodeOccurrence

logger = logging.getLogger(__name__)

_PIPELINE_TOML = Path(__file__).resolve().parent.parent / "pipeline.toml"


#: PyPI distribution name -> importable module root, for the cases where they differ.
#: Keys are canonical (see `_canonical_distribution`); without them CodeQL matches
#: nothing and the retriever silently reports zero occurrences.
IMPORT_NAME_OVERRIDES: dict[str, str] = {
    "attrs": "attr",
    "beautifulsoup4": "bs4",
    "msgpack-python": "msgpack",
    "mysqlclient": "MySQLdb",
    "opencv-python": "cv2",
    "pillow": "PIL",
    "protobuf": "google.protobuf",
    "pycryptodome": "Crypto",
    "python-dateutil": "dateutil",
    "python-docx": "docx",
    "python-magic": "magic",
    "pyyaml": "yaml",
    "scikit-learn": "sklearn",
}

#: Directory names that never hold migration targets. `.venv` is load-bearing:
#: `utils.pipeline_setup` creates the target venv inside the target repo, so the
#: CodeQL database also indexes the dependency's own source.
EXCLUDED_DIR_NAMES = frozenset({
    ".eggs",
    ".git",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "site-packages",
    "venv",
})

_TEST_DIR_NAMES = frozenset({"test", "testing", "tests"})


@dataclass(frozen=True)
class CodeRetrievalLimits:
    """Context window per occurrence and caps on manifest size."""

    context_lines: int = 3

    # The whole manifest is serialized into the migrator prompt, so these bound
    # prompt size as much as they bound noise.
    max_occurrences_per_file: int = 12
    max_occurrences: int = 80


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


def import_name_for(distribution: str) -> str:
    """Module root to feed `API::moduleImport` for a PyPI distribution name."""
    canonical = _canonical_distribution(distribution)
    override = IMPORT_NAME_OVERRIDES.get(canonical)
    if override:
        return override
    return canonical.replace("-", "_")


def is_production_python_file(path: Path) -> bool:
    if path.suffix != ".py":
        return False

    parts = set(path.parts)
    if parts & EXCLUDED_DIR_NAMES or parts & _TEST_DIR_NAMES:
        return False

    return not (path.name.startswith("test_") or path.name.endswith("_test.py"))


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
) -> CodeOccurrence | None:
    """Map one CodeQL row to a `CodeOccurrence`, or `None` if it is not migratable."""
    raw_path = row.get("filePath")
    if not raw_path:
        return None

    path = Path(raw_path).resolve()
    try:
        relative = path.relative_to(target_root)
    except ValueError:
        return None

    if not is_production_python_file(relative):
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
    )


def dedupe_and_cap(
    occurrences: Iterable[CodeOccurrence],
    limits: CodeRetrievalLimits,
) -> tuple[list[CodeOccurrence], int]:
    """Drop duplicates, order deterministically, apply the caps; report drops."""
    unique: dict[tuple, CodeOccurrence] = {}
    duplicates = 0
    for occurrence in occurrences:
        key = (
            occurrence.file_path,
            occurrence.line_start,
            occurrence.line_end,
            occurrence.api_call,
            occurrence.package_name,
        )
        if key in unique:
            duplicates += 1
            continue
        unique[key] = occurrence

    ordered = sorted(
        unique.values(),
        key=lambda o: (o.file_path, o.line_start, o.api_call),
    )

    per_file: dict[str, int] = {}
    kept: list[CodeOccurrence] = []
    for occurrence in ordered:
        seen = per_file.get(occurrence.file_path, 0)
        if seen >= limits.max_occurrences_per_file:
            continue
        per_file[occurrence.file_path] = seen + 1
        kept.append(occurrence)
        if len(kept) >= limits.max_occurrences:
            break

    return kept, len(ordered) - len(kept)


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
