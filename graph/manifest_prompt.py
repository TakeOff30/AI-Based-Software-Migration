"""Render the `OccurrenceManifest` for the migrator prompt.

One line per (file, member): its API status, every line it is used on, and one
example use. Eighty raw rows of a Django project fold into a few dozen lines,
nothing is dropped, and the status column says which members are certain leads.
Test-harness rows (R_test) follow in their own section.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from models import CodeOccurrence, OccurrenceManifest

#: pytest's `E   ...` lines, the last line of a traceback, and the FAILED/ERROR summary.
_RE_ERROR_LINE = re.compile(r"^E\s|\b\w*(?:Error|Exception|Warning)\b|^(?:FAILED|ERROR)\b")
_RE_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RE_IMPORT = re.compile(r"^\s*(?:from\s+\S+\s+import\b|import\s)")

_STATUS_ORDER = {"removed": 0, "unknown": 1, "kept": 2}
_MAX_LOCATIONS_SHOWN = 8

LEGEND = (
    "Status: removed = the member no longer exists in the upgraded version; "
    "kept = it still exists (its signature or behaviour may still have changed); "
    "unknown = not resolvable. An indented `signature:` line under a member names its "
    "parameter change between the two versions; patch every listed line accordingly."
)
HINT_LEGEND = " * = named in the failing test output."
HARNESS_HEADING = (
    "# Test harness: the changed packages used inside tests. Edit only setup, fixtures, "
    "mocks and calls here, and move them to the new library. Never change asserts, expected values, "
    "test names or skip markers, and never stand in for a library (see the test-file rules)."
)


def members_named_in_errors(text: str) -> set[str]:
    """Identifiers on the error lines of a test run; a manifest row using one is a lead."""
    names: set[str] = set()
    for line in text.splitlines():
        if _RE_ERROR_LINE.search(line):
            names.update(_RE_IDENTIFIER.findall(line))
    return names


@dataclass
class MemberUsage:
    """All uses of one member in one file, as one prompt line."""

    package: str
    member: str
    status: str
    hinted: bool
    rows: list[CodeOccurrence] = field(default_factory=list)
    signature_change: str | None = None

    @property
    def qualified(self) -> str:
        return f"{self.package}.{self.member}"

    @property
    def status_mark(self) -> str:
        return self.status + ("*" if self.hinted else "")

    @property
    def locations(self) -> str:
        spans = [
            f"L{r.line_start}" + (f"-{r.line_end}" if r.line_end > r.line_start else "")
            for r in self.rows
        ]
        shown = spans[:_MAX_LOCATIONS_SHOWN]
        if len(spans) > _MAX_LOCATIONS_SHOWN:
            shown.append(f"(+{len(spans) - _MAX_LOCATIONS_SHOWN} more)")
        return " ".join(shown)

    @property
    def example(self) -> str:
        """A real use beats the import line; only the first line of a multi-line snippet."""
        uses = [r for r in self.rows if not _RE_IMPORT.match(r.snippet)] or self.rows
        return uses[0].snippet.strip().splitlines()[0] if uses[0].snippet.strip() else ""

    @property
    def sort_key(self) -> tuple:
        return (_STATUS_ORDER.get(self.status, 1), self.rows[0].line_start, self.member)


class ManifestPromptRenderer:
    """Text block for the migrator's user message, one section per file."""

    def __init__(self, target_root: Path) -> None:
        # The spec may name the repo relative to the cwd; CodeQL reports absolute paths.
        self._root = Path(target_root).resolve()

    def render(self, manifest: OccurrenceManifest | None, *, error_text: str | None) -> str:
        if manifest is None:
            return "OccurrenceManifest: null"
        hinted = members_named_in_errors(error_text) if error_text else set()
        harness = self._harness_section(manifest, hinted)
        if not manifest.occurrences:
            return "\n".join([f"OccurrenceManifest: empty. {manifest.search_summary}", *harness])

        usages_by_file = self._fold(manifest.occurrences, hinted)
        members = sum(len(us) for us in usages_by_file.values())
        lines = [
            f"OccurrenceManifest: {len(manifest.occurrences)} uses of {members} members "
            f"in {len(usages_by_file)} files. Paths are relative to {self._root}; the file tools take them as they are.",
            LEGEND + (HINT_LEGEND if hinted else ""),
            manifest.search_summary,
            *self._file_sections(usages_by_file),
            *harness,
        ]
        return "\n".join(lines)

    def _harness_section(self, manifest: OccurrenceManifest, hinted: set[str]) -> list[str]:
        if not manifest.test_occurrences:
            return []
        companions = [
            f"{c.distribution} requires {', '.join(c.depends_on)}" for c in manifest.test_companions
        ]
        note = (
            [f"Test companions ({'; '.join(companions)}) stop working without the removed package; "
             "move their uses to the new library's equivalent."]
            if companions
            else []
        )
        return ["", HARNESS_HEADING, *note, *self._file_sections(self._fold(manifest.test_occurrences, hinted))]

    def _file_sections(self, usages_by_file: dict[str, list[MemberUsage]]) -> list[str]:
        member_width = max(len(u.qualified) for us in usages_by_file.values() for u in us)
        location_width = max(len(u.locations) for us in usages_by_file.values() for u in us)
        lines: list[str] = []
        for file_path in sorted(usages_by_file, key=self._relative):
            lines.append("")
            lines.append(f"## {self._relative(file_path)}")
            for usage in sorted(usages_by_file[file_path], key=lambda u: u.sort_key):
                lines.append(
                    f"  {usage.status_mark:<9} {usage.qualified:<{member_width}}  "
                    f"{usage.locations:<{location_width}}  {usage.example}".rstrip()
                )
                if usage.signature_change:
                    lines.append(f"        signature: {usage.signature_change}")
        return lines

    @staticmethod
    def _fold(rows: list[CodeOccurrence], hinted: set[str]) -> dict[str, list[MemberUsage]]:
        folded: dict[str, dict[tuple[str, str], MemberUsage]] = {}
        for row in sorted(rows, key=lambda r: (r.file_path, r.line_start)):
            per_file = folded.setdefault(row.file_path, {})
            usage = per_file.get((row.package_name, row.api_call))
            if usage is None:
                usage = MemberUsage(
                    package=row.package_name,
                    member=row.api_call,
                    status=row.api_status,
                    hinted=row.api_call in hinted,
                )
                per_file[(row.package_name, row.api_call)] = usage
            elif _STATUS_ORDER.get(row.api_status, 1) < _STATUS_ORDER.get(usage.status, 1):
                usage.status = row.api_status
            usage.signature_change = usage.signature_change or row.signature_change
            usage.rows.append(row)
        return {path: list(usages.values()) for path, usages in folded.items()}

    def _relative(self, file_path: str) -> str:
        try:
            return Path(file_path).resolve().relative_to(self._root).as_posix()
        except ValueError:
            return file_path
