"""Judge each manifest row against the package's API surface at both versions.

CodeQL lists every use of a package; it cannot say which member changed. The
package can: a member that exists at the source version and not at the target
version is a removal, whatever the tests say. `removed` is a certain lead,
`kept` only means the name still resolves (its signature or behaviour may have
changed), `unknown` that the surface could not be resolved.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from typing import Any, Protocol

from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from candidate_retrieval.services.api_surface import MavenApiSurface
from candidate_retrieval.services.runtime_surface import PyPIRuntimeSurface, preferred_pythons
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from models import CodeOccurrence, OccurrenceManifest, SBOMDiff
from models.code_retriever.code_occurence import ApiStatus
from models.pipeline_state import PipelineState
from utils import log_agent_invoke_end, log_agent_invoke_error, log_agent_invoke_start

logger = logging.getLogger(__name__)

_NODE_NAME = "annotate_manifest"
_SNAPSHOT_DIR_ENV = "CANDIDATE_RETRIEVAL_SNAPSHOT_DIR"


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


def _surfaces_for(ecosystem_name: str, python_version: str | None = None) -> SurfacePaths:
    ecosystem = MavenEcosystem() if ecosystem_name == "maven" else PyPIEcosystem()
    store = SnapshotStore(
        root=os.getenv(_SNAPSHOT_DIR_ENV, "./snapshots"),
        snapshot_id="api_surface",
        mode=SnapshotMode.RECORD,
    )
    return EcosystemSurfacePaths(ecosystem, store, python_version=python_version)


_RE_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _last_identifier(member: str) -> str | None:
    """`np.linalg.norm(x)` -> `norm`: the LLM retriever writes members free-form."""
    names = _RE_IDENTIFIER.findall(member.split("(", 1)[0])
    return names[-1] if names else None


def _resolves(path: str | None, member: str, surface: set[str]) -> bool:
    """Whether a use resolves in `surface`.

    A row with a CodeQL path must match it exactly: the runtime surface records
    names where code reaches them (`marshmallow.Schema.load`), and a looser tail
    match called `openpyxl.worksheet.Worksheet` kept because
    `openpyxl.worksheet.worksheet.Worksheet` exists. A row without a path (the
    LLM retriever's) falls back to the last identifier of its member name.
    """
    if path:
        return path in surface
    leaf = _last_identifier(member)
    return leaf is not None and any(candidate.endswith(f".{leaf}") for candidate in surface)


def _canonical(package: str) -> str:
    """PyPI canonical form, so `NumPy` and `Flask_JWT_Extended` meet their SBOM keys."""
    return package.strip().lower().replace("_", "-").replace(".", "-")


class ApiStatusAnnotator:
    def __init__(self, surfaces: SurfacePaths) -> None:
        self._surfaces = surfaces

    def annotate(self, manifest: OccurrenceManifest, sbom_diff: SBOMDiff) -> OccurrenceManifest:
        """A copy of `manifest` with `api_status` set and a per-package note appended."""
        rows = [occurrence.model_copy() for occurrence in manifest.occurrences]
        upgraded = {_canonical(name): (name, change) for name, change in sbom_diff.upgraded.items()}
        notes: list[str] = []
        for canonical in sorted({_canonical(o.package_name) for o in rows}):
            if canonical not in upgraded:
                continue
            package, change = upgraded[canonical]
            new = self._surfaces.paths(package, change.to_version)
            old = self._surfaces.paths(package, change.from_version) if new else None
            label = f"{package} {change.from_version} -> {change.to_version}"
            if new is None:
                notes.append(f"{label}: API surface unavailable, rows left unknown.")
                continue
            counts: Counter[str] = Counter()
            for occurrence in rows:
                if _canonical(occurrence.package_name) == canonical:
                    occurrence.api_status = self._status(occurrence, old, new)
                    counts[occurrence.api_status] += 1
            notes.append(
                f"{label}: removed {counts['removed']}, kept {counts['kept']}, "
                f"unknown {counts['unknown']}."
            )
        summary = manifest.search_summary
        if notes:
            summary = f"{summary} API surface: {' '.join(notes)}"
        return OccurrenceManifest(occurrences=rows, search_summary=summary, empty=not rows)

    @staticmethod
    def _status(occurrence: CodeOccurrence, old: set[str] | None, new: set[str]) -> ApiStatus:
        if _resolves(occurrence.api_path, occurrence.api_call, new):
            return "kept"
        if old and _resolves(occurrence.api_path, occurrence.api_call, old):
            return "removed"
        return "unknown"


def annotate_manifest_node(state: PipelineState) -> dict[str, Any]:
    """Graph node between retrieval and migration; no model, fails soft."""
    manifest = state.occurrence_manifest
    if manifest is None or not manifest.occurrences:
        return {}
    spec = state.migration_spec
    started_at = log_agent_invoke_start(
        _NODE_NAME,
        {"rows": len(manifest.occurrences), "upgraded": sorted(spec.sbom_diff.upgraded)},
    )
    try:
        surfaces = _surfaces_for(spec.ecosystem, spec.python_version)
        annotated = ApiStatusAnnotator(surfaces).annotate(manifest, spec.sbom_diff)
    except Exception as exc:
        log_agent_invoke_error(_NODE_NAME, started_at, exc)
        logger.warning("Manifest annotation failed; rows stay unknown: %s", exc)
        return {}
    log_agent_invoke_end(
        _NODE_NAME,
        started_at,
        {"api_surface": annotated.search_summary.split(" API surface: ")[-1]},
    )
    return {"occurrence_manifest": annotated}
