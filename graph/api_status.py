"""Judge each manifest row against the package's API surface at both versions.

A code reviewer, deterministic or not, lists uses of a package; it cannot say
which member changed. The package can: a member that exists at the source
version and not at the target version is a removal, whatever the tests say.
`removed` is a certain lead, `kept` only means the name still resolves (its
signature or behaviour may have changed), `unknown` that the surface could not
be resolved. The orchestrator reads the per-package counts from the
`run_code_reviewer` tool response; the fixer sees the status on every row.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Protocol

from packaging.version import InvalidVersion, Version

from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from candidate_retrieval.services.api_surface import MavenApiSurface
from candidate_retrieval.services.runtime_surface import PyPIRuntimeSurface, preferred_pythons
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from models import Blackboard, CodeOccurrence, OccurrenceManifest, SBOMDiff
from models.code_retriever.code_occurence import ApiStatus

logger = logging.getLogger(__name__)

_SNAPSHOT_DIR_ENV = "CANDIDATE_RETRIEVAL_SNAPSHOT_DIR"
_RE_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MAX_REMOVED_LISTED = 25


class SurfacePaths(Protocol):
    def paths(self, package: str, version: str) -> set[str] | None:
        """Qualified names of the package's public API at `version`; None if unavailable."""


class EcosystemSurfacePaths:
    """Per-version surfaces, recorded on disk so a version is extracted once.

    PyPI packages are imported in a scratch venv (`PyPIRuntimeSurface`): the
    static reader misses C-extension members and namespaces built at import
    time. Maven artifacts are read from the jar with `javap`.
    """

    def __init__(
        self, ecosystem: Ecosystem, store: SnapshotStore, *, python_version: str | None = None
    ) -> None:
        self._ecosystem = ecosystem
        self._maven = (
            MavenApiSurface(ecosystem, store) if isinstance(ecosystem, MavenEcosystem) else None
        )
        self._pypi = (
            None
            if self._maven
            else PyPIRuntimeSurface(store, pythons=preferred_pythons(python_version))
        )

    def paths(self, package: str, version: str) -> set[str] | None:
        try:
            if self._pypi is not None:
                return self._pypi.paths(package, version)
            surface = self._maven.surface(self._ecosystem.ref(package, version))
            return set(surface) or None
        except Exception as exc:  # network, install or parser failure: judge nothing
            logger.warning("API surface of %s %s unavailable: %s", package, version, exc)
            return None


def surfaces_for(ecosystem_name: str, python_version: str | None = None) -> SurfacePaths:
    ecosystem = MavenEcosystem() if ecosystem_name == "maven" else PyPIEcosystem()
    store = SnapshotStore(
        root=os.getenv(_SNAPSHOT_DIR_ENV, "./snapshots"),
        snapshot_id="api_surface",
        mode=SnapshotMode.RECORD,
    )
    return EcosystemSurfacePaths(ecosystem, store, python_version=python_version)


def _last_identifier(member: str) -> str | None:
    """`np.linalg.norm(x)` -> `norm`: an LLM reviewer writes members free-form."""
    names = _RE_IDENTIFIER.findall(member.split("(", 1)[0])
    return names[-1] if names else None


def _resolves(path: str | None, member: str, surface: set[str]) -> bool:
    """Whether a use resolves in `surface`.

    A row with a CodeQL path must match it exactly: the runtime surface records
    names where code reaches them (`marshmallow.Schema.load`), and a looser tail
    match called `openpyxl.worksheet.Worksheet` kept because
    `openpyxl.worksheet.worksheet.Worksheet` exists. A row without a path falls
    back to the last identifier of its member name.
    """
    if path:
        return path in surface
    leaf = _last_identifier(member)
    return leaf is not None and any(candidate.endswith(f".{leaf}") for candidate in surface)


def _is_version(text: str | None) -> bool:
    """Benchmark SBOMs carry `unknown` for unpinned source versions; nothing to fetch for that."""
    if not text:
        return False
    try:
        Version(text)
    except InvalidVersion:
        return False
    return True


def _canonical(package: str) -> str:
    """PyPI canonical form, so `NumPy` and `Flask_JWT_Extended` meet their SBOM keys."""
    return package.strip().lower().replace("_", "-").replace(".", "-")


@dataclass
class AnnotationResult:
    """The annotated manifest plus the per-package figures the orchestrator is told."""

    manifest: OccurrenceManifest
    counts: dict[str, Counter] = field(default_factory=dict)
    unavailable_packages: list[str] = field(default_factory=list)

    @property
    def totals(self) -> dict[str, int]:
        total: Counter = Counter()
        for counter in self.counts.values():
            total.update(counter)
        return {status: total.get(status, 0) for status in ("removed", "kept", "unknown")}

    @property
    def removed(self) -> list[CodeOccurrence]:
        return [o for o in self.manifest.occurrences if o.api_status == "removed"]

    def removed_members(self, target_root: str | None = None) -> list[str]:
        """`package.member  file:line` per removed member and file, capped for the tool reply."""
        seen: dict[tuple[str, str, str], int] = {}
        for row in self.removed:
            seen.setdefault((row.package_name, row.api_call, row.file_path), row.line_start)
        lines = []
        for (package, member, file_path), line in list(seen.items())[:_MAX_REMOVED_LISTED]:
            shown = file_path
            prefix = (target_root or "").rstrip("/") + "/"
            if target_root and file_path.startswith(prefix):
                shown = file_path[len(prefix):]
            lines.append(f"{package}.{member}  {shown}:{line}")
        return lines


class ApiStatusAnnotator:
    def __init__(self, surfaces: SurfacePaths) -> None:
        self._surfaces = surfaces

    def annotate(self, manifest: OccurrenceManifest, sbom_diff: SBOMDiff) -> AnnotationResult:
        """A copy of `manifest` with `api_status` set and a per-package note appended."""
        rows = [occurrence.model_copy() for occurrence in manifest.occurrences]
        upgraded = {_canonical(name): (name, change) for name, change in sbom_diff.upgraded.items()}
        result = AnnotationResult(manifest=manifest)
        notes: list[str] = []
        for canonical in sorted({_canonical(o.package_name) for o in rows}):
            if canonical not in upgraded:
                continue
            package, change = upgraded[canonical]
            new = self._surfaces.paths(package, change.to_version) if _is_version(change.to_version) else None
            old = (
                self._surfaces.paths(package, change.from_version)
                if new and _is_version(change.from_version)
                else None
            )
            label = f"{package} {change.from_version} -> {change.to_version}"
            if new is None:
                result.unavailable_packages.append(package)
                notes.append(f"{label}: API surface unavailable, rows left unknown.")
                continue
            counts: Counter = Counter()
            for occurrence in rows:
                if _canonical(occurrence.package_name) == canonical:
                    occurrence.api_status = self._status(occurrence, old, new)
                    counts[occurrence.api_status] += 1
            result.counts[package] = counts
            notes.append(
                f"{label}: removed {counts['removed']}, kept {counts['kept']}, "
                f"unknown {counts['unknown']}."
            )
        summary = manifest.search_summary
        if notes:
            summary = f"{summary} API surface: {' '.join(notes)}"
        result.manifest = manifest.model_copy(
            update={"occurrences": rows, "search_summary": summary, "empty": not rows}
        )
        return result

    @staticmethod
    def _status(occurrence: CodeOccurrence, old: set[str] | None, new: set[str]) -> ApiStatus:
        if _resolves(occurrence.api_path, occurrence.api_call, new):
            return "kept"
        if old and _resolves(occurrence.api_path, occurrence.api_call, old):
            return "removed"
        return "unknown"


def annotate_blackboard_manifest(board: Blackboard) -> AnnotationResult | None:
    """Annotate `board.manifest` in place; None when there is nothing to judge. Fails soft."""
    manifest = board.manifest
    if manifest is None or not manifest.occurrences:
        return None
    spec = board.spec
    try:
        surfaces = surfaces_for(spec.ecosystem, spec.python_version)
        result = ApiStatusAnnotator(surfaces).annotate(manifest, spec.sbom_diff)
    except Exception as exc:  # the manifest is still usable without status
        logger.warning("Manifest annotation failed; rows stay unknown: %s", exc)
        return None
    board.manifest = result.manifest
    return result


def status_fields(result: AnnotationResult | None, target_root: str | None = None) -> dict:
    """The status figures every `run_code_reviewer` response carries, whichever reviewer ran."""
    if result is None:
        return {"api_status": None, "removed_members": [], "surface_unavailable_packages": []}
    return {
        "api_status": result.totals,
        "removed_members": result.removed_members(target_root),
        "surface_unavailable_packages": result.unavailable_packages,
    }
