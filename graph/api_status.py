"""Judge each manifest row against the package's API surface at both versions.

The code reviewer lists uses of a package; it cannot say which member changed. The package can: a member that exists at the source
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
from typing import Iterable, Protocol

from packaging.version import InvalidVersion, Version

from candidate_retrieval.ecosystems import Ecosystem, MavenEcosystem, PyPIEcosystem
from candidate_retrieval.services.api_surface import MavenApiSurface
from candidate_retrieval.services.runtime_surface import (
    PyPIRuntimeSurface,
    PythonStdlibSurface,
    preferred_pythons,
)
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from models import Blackboard, CodeOccurrence, OccurrenceManifest, SBOMDiff, VersionChange
from models.code_retriever.code_occurence import ApiStatus
from models.input_layer import MigrationSpec
from models.input_layer.sbom_diff import INTERPRETER_PACKAGE
from utils.code_retrieval import import_name_for

logger = logging.getLogger(__name__)

_SNAPSHOT_DIR_ENV = "CANDIDATE_RETRIEVAL_SNAPSHOT_DIR"
_RE_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RE_DOTTED_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+")
_MAX_REMOVED_LISTED = 25


class SurfacePaths(Protocol):
    def paths(self, package: str, version: str) -> set[str] | None:
        """Qualified names of the package's public API at `version`; None if unavailable."""

    def params(self, package: str, version: str) -> dict[str, list] | None:
        """`[name, kind, has_default]` rows per callable path at `version`; None if unavailable."""


class EcosystemSurfacePaths:
    """Per-version surfaces, recorded on disk so a version is extracted once.

    PyPI packages are imported in a scratch venv (`PyPIRuntimeSurface`): the
    static reader misses C-extension members and namespaces built at import
    time. The interpreter pseudo-package `python` is the stdlib of that Python
    version (`PythonStdlibSurface`). Maven artifacts are read from the jar with
    `javap`.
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
        self._stdlib = None if self._maven else PythonStdlibSurface(store)

    def paths(self, package: str, version: str) -> set[str] | None:
        try:
            if package == INTERPRETER_PACKAGE and self._stdlib is not None:
                return self._stdlib.paths(version)
            if self._pypi is not None:
                return self._pypi.paths(package, version)
            surface = self._maven.surface(self._ecosystem.ref(package, version))
            return set(surface) or None
        except Exception as exc:  # network, install or parser failure: judge nothing
            logger.warning("API surface of %s %s unavailable: %s", package, version, exc)
            return None

    def params(self, package: str, version: str) -> dict[str, list] | None:
        """Only PyPI surfaces carry parameters; stdlib rows are kept only when removed."""
        if package == INTERPRETER_PACKAGE or self._pypi is None:
            return None
        try:
            return self._pypi.params(package, version)
        except Exception as exc:
            logger.warning("Parameters of %s %s unavailable: %s", package, version, exc)
            return None


def _snapshot_store() -> SnapshotStore:
    return SnapshotStore(
        root=os.getenv(_SNAPSHOT_DIR_ENV, "./snapshots"),
        snapshot_id="api_surface",
        mode=SnapshotMode.RECORD,
    )


def surfaces_for(ecosystem_name: str, python_version: str | None = None) -> SurfacePaths:
    ecosystem = MavenEcosystem() if ecosystem_name == "maven" else PyPIEcosystem()
    return EcosystemSurfacePaths(ecosystem, _snapshot_store(), python_version=python_version)


class InterpreterSurface(Protocol):
    def paths(self, version: str) -> set[str] | None:
        """Stdlib names at `version`; None without an interpreter."""

    def resolves(self, version: str, paths: list[str]) -> dict[str, bool] | None:
        """Whether each dotted path resolves on `version`; None without an interpreter."""


class InterpreterJudge:
    """Status of stdlib rows for an interpreter upgrade.

    The recorded surfaces answer most rows exactly. A path in neither surface is
    not settled as `unknown`: a `dir()` walk misses names a module serves through
    `__getattr__` (3.8 still answers `collections.Mapping` that way) and members
    of instances (`os.environ.get`). Those paths, the ones the repo actually
    uses, are resolved on the new interpreter and then on the old one.
    """

    def __init__(self, surface: InterpreterSurface, change: VersionChange) -> None:
        self._surface = surface
        self._change = change
        self._new = surface.paths(change.to_version) if _is_version(change.to_version) else None
        self._old = (
            surface.paths(change.from_version)
            if self._new is not None and _is_version(change.from_version)
            else None
        )

    @property
    def available(self) -> bool:
        return self._new is not None

    @property
    def known_modules(self) -> set[str]:
        """Top-level modules either interpreter has, removed ones included."""
        return {path.split(".")[0] for path in (self._new or set()) | (self._old or set())}

    def judge(self, rows: list[CodeOccurrence]) -> Counter:
        """Set `api_status` on every row in place; the per-status counts."""
        if self._new is None:
            for row in rows:
                row.api_status = "unknown"
            return Counter({"unknown": len(rows)})
        ambiguous: dict[int, str] = {}
        for index, row in enumerate(rows):
            path = self._path_of(row)
            if path is None:
                row.api_status = "unknown"
            elif path in self._new:
                row.api_status = "kept"
            elif self._old and path in self._old:
                row.api_status = "removed"
            else:
                ambiguous[index] = path
        if ambiguous:
            self._probe(rows, ambiguous)
        return Counter(row.api_status for row in rows)

    def _path_of(self, row: CodeOccurrence) -> str | None:
        """The dotted stdlib path to judge, or None when the row names no such path.

        Agent rows carry no CodeQL path; when their member is a dotted chain rooted
        in a stdlib module (`collections.Callable`) it is that path. The last-
        identifier fallback used for packages is wrong here: `Callable` alone
        matches `typing.Callable` and would call a removed alias `kept`.
        """
        if row.api_path:
            return row.api_path
        member = row.api_call.split("(", 1)[0].strip()
        if not _RE_DOTTED_PATH.fullmatch(member):
            return None
        return member if member.split(".")[0] in self.known_modules else None

    def _probe(self, rows: list[CodeOccurrence], paths_by_row: dict[int, str]) -> None:
        paths = sorted(set(paths_by_row.values()))
        on_new = self._surface.resolves(self._change.to_version, paths) or {}
        left = [path for path in paths if not on_new.get(path)]
        on_old = self._surface.resolves(self._change.from_version, left) or {}
        for index, path in paths_by_row.items():
            if on_new.get(path):
                rows[index].api_status = "kept"
            elif on_old.get(path):
                rows[index].api_status = "removed"
            else:
                rows[index].api_status = "unknown"


def interpreter_judge_for(spec: MigrationSpec) -> InterpreterJudge | None:
    """A judge for the `python` entry of the diff; None when the interpreter did not change."""
    change = spec.sbom_diff.upgraded.get(INTERPRETER_PACKAGE)
    if change is None or spec.ecosystem != "pypi":
        return None
    return InterpreterJudge(PythonStdlibSurface(_snapshot_store()), change)


def _last_identifier(member: str) -> str | None:
    """`np.linalg.norm(x)` -> `norm`: a row whose member name is free-form."""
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


_VARIADIC_KINDS = frozenset({"VAR_POSITIONAL", "VAR_KEYWORD"})
_KIND_LABELS = {
    "POSITIONAL_ONLY": "positional-only",
    "POSITIONAL_OR_KEYWORD": "positional-or-keyword",
    "KEYWORD_ONLY": "keyword-only",
}


_MAX_PARAMETERS_NAMED = 5


def _named(names: list[str], verb_singular: str, verb_plural: str) -> str:
    shown = ", ".join(f"`{name}`" for name in names[:_MAX_PARAMETERS_NAMED])
    if len(names) > _MAX_PARAMETERS_NAMED:
        shown += f" and {len(names) - _MAX_PARAMETERS_NAMED} more"
    return f"{shown} {verb_singular if len(names) == 1 else verb_plural}"


def describe_parameter_change(old: list | None, new: list | None) -> str | None:
    """What changed between two `[name, kind, has_default]` parameter lists; None if nothing.

    Conservative on purpose, because each note asks the fixer for an edit: a parameter
    missing from a new signature that takes `**kwargs` may still be accepted, so it is
    not reported as removed. Changes of one kind are grouped and capped (pandas 2.0 made
    50 `read_csv` parameters keyword-only at once).
    """
    if not old or not new:
        return None
    old_named = [p for p in old if p[1] not in _VARIADIC_KINDS]
    new_named = [p for p in new if p[1] not in _VARIADIC_KINDS]
    old_by_name = {p[0]: p for p in old_named}
    new_by_name = {p[0]: p for p in new_named}
    takes_kwargs = any(p[1] == "VAR_KEYWORD" for p in new)
    renamed: list[str] = []
    removed: list[str] = []
    required: list[str] = []
    kind_changes: dict[str, list[str]] = {}
    renamed_to: set[str] = set()
    for position, (name, kind, _) in enumerate(old_named):
        if name in new_by_name:
            continue
        successor = new_named[position] if position < len(new_named) else None
        if successor and successor[0] not in old_by_name and successor[1] == kind:
            renamed.append(f"`{name}` renamed to `{successor[0]}`")
            renamed_to.add(successor[0])
        elif not takes_kwargs:
            removed.append(name)
    for name, kind, has_default in new_named:
        before = old_by_name.get(name)
        if before is None:
            if name not in renamed_to and not has_default:
                required.append(name)
            continue
        if before[1] != kind:
            kind_changes.setdefault(_KIND_LABELS.get(kind, kind), []).append(name)
        if before[2] and not has_default:
            required.append(name)
    changes = list(renamed)
    if removed:
        changes.append(_named(removed, "removed", "removed"))
    changes.extend(
        _named(names, f"is now {label}", f"are now {label}") for label, names in kind_changes.items()
    )
    if required:
        changes.append(_named(required, "is now required", "are now required"))
    return "; ".join(changes) or None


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

    @property
    def signature_changes(self) -> int:
        return sum(1 for o in self.manifest.occurrences if o.signature_change)

    def removed_members(self, target_root: str | None = None) -> list[str]:
        """`dotted.member  file:line` per removed member and file, capped for the tool reply.

        The dotted API path is shown when the row has one (`collections.Mapping`
        rather than `python.Mapping`); a row without one falls back to `package.member`.
        """
        seen: dict[tuple[str, str], int] = {}
        for row in self.removed:
            seen.setdefault((row.api_path or f"{row.package_name}.{row.api_call}", row.file_path), row.line_start)
        lines = []
        for (member, file_path), line in list(seen.items())[:_MAX_REMOVED_LISTED]:
            shown = file_path
            prefix = (target_root or "").rstrip("/") + "/"
            if target_root and file_path.startswith(prefix):
                shown = file_path[len(prefix):]
            lines.append(f"{member}  {shown}:{line}")
        return lines


class ApiStatusAnnotator:
    def __init__(
        self, surfaces: SurfacePaths, interpreter_judge: InterpreterJudge | None = None
    ) -> None:
        self._surfaces = surfaces
        self._interpreter_judge = interpreter_judge

    def annotate(
        self, manifest: OccurrenceManifest, sbom_diff: SBOMDiff, replaced: Iterable[str] = ()
    ) -> AnnotationResult:
        """A copy of `manifest` with `api_status` set and a per-package note appended.

        Every use of a package that leaves the environment (removed in the SBOM diff) or
        that a substitution replaces (`replaced`) is `removed`: all of it must go, whatever
        its API surface says. Upgraded packages are judged against their two surfaces.
        """
        rows = [occurrence.model_copy() for occurrence in manifest.occurrences]
        upgraded = {_canonical(name): (name, change) for name, change in sbom_diff.upgraded.items()}
        result = AnnotationResult(manifest=manifest)
        notes: list[str] = []
        leaving = _leaving_packages(sbom_diff.removed, replaced)
        handled: set[str] = set()
        for occurrence in rows:
            key = next(
                (k for k in (_canonical(occurrence.package_name), _root_key(occurrence.package_name)) if k in leaving),
                None,
            )
            if key is not None:
                name, _ = leaving[key]
                occurrence.api_status = "removed"
                result.counts.setdefault(name, Counter())["removed"] += 1
                handled.add(_canonical(occurrence.package_name))
        for name, reason in dict(leaving.values()).items():
            if name in result.counts:
                notes.append(f"{name}: {reason}, every use must go ({result.counts[name]['removed']} rows).")
        for canonical in sorted({_canonical(o.package_name) for o in rows}):
            if canonical not in upgraded or canonical in handled:
                continue
            package, change = upgraded[canonical]
            label = f"{package} {change.from_version} -> {change.to_version}"
            if canonical == INTERPRETER_PACKAGE and self._interpreter_judge is not None:
                mine = [o for o in rows if _canonical(o.package_name) == canonical]
                counts = self._interpreter_judge.judge(mine)
                if not self._interpreter_judge.available:
                    result.unavailable_packages.append(package)
                    notes.append(f"{label}: interpreter unavailable, stdlib rows left unknown.")
                    continue
                result.counts[package] = counts
                notes.append(_counts_note(label, counts))
                continue
            new = self._surfaces.paths(package, change.to_version) if _is_version(change.to_version) else None
            old = (
                self._surfaces.paths(package, change.from_version)
                if new and _is_version(change.from_version)
                else None
            )
            if new is None:
                result.unavailable_packages.append(package)
                notes.append(f"{label}: API surface unavailable, rows left unknown.")
                continue
            counts: Counter = Counter()
            for occurrence in rows:
                if _canonical(occurrence.package_name) == canonical:
                    occurrence.api_status = self._status(occurrence, old, new)
                    counts[occurrence.api_status] += 1
            self._mark_signature_changes(
                [o for o in rows if _canonical(o.package_name) == canonical], package, change
            )
            result.counts[package] = counts
            notes.append(_counts_note(label, counts))
        summary = manifest.search_summary
        if notes:
            summary = f"{summary} API surface: {' '.join(notes)}"
        result.manifest = manifest.model_copy(
            update={"occurrences": rows, "search_summary": summary, "empty": not rows}
        )
        return result

    def _mark_signature_changes(
        self, rows: list[CodeOccurrence], package: str, change: VersionChange
    ) -> None:
        """Parameter changes of `kept` members; only rows with an exact API path are compared."""
        kept = [o for o in rows if o.api_status == "kept" and o.api_path]
        if not kept or not _is_version(change.from_version):
            return
        old = self._surfaces.params(package, change.from_version)
        new = self._surfaces.params(package, change.to_version)
        if not old or not new:
            return
        for occurrence in kept:
            occurrence.signature_change = describe_parameter_change(
                old.get(occurrence.api_path), new.get(occurrence.api_path)
            )

    @staticmethod
    def _status(occurrence: CodeOccurrence, old: set[str] | None, new: set[str]) -> ApiStatus:
        if _resolves(occurrence.api_path, occurrence.api_call, new):
            return "kept"
        if old and _resolves(occurrence.api_path, occurrence.api_call, old):
            return "removed"
        return "unknown"


def _root_key(package: str) -> str:
    """`OpenSSL.crypto` and `requests_oauthlib` meet `pyOpenSSL` and `requests-oauthlib`."""
    return _canonical(package.split(".")[0])


def _leaving_packages(removed: Iterable[str], replaced: Iterable[str]) -> dict[str, tuple[str, str]]:
    """Root key -> (package, reason) for every package whose uses must all go."""
    leaving: dict[str, tuple[str, str]] = {}
    for names, reason in ((replaced, "replaced by the substitution"), (removed, "leaves the environment")):
        for name in names:
            for key in {_canonical(name), _canonical(import_name_for(name))}:
                leaving.setdefault(key, (name, reason))
    return leaving


def _counts_note(label: str, counts: Counter) -> str:
    return f"{label}: removed {counts['removed']}, kept {counts['kept']}, unknown {counts['unknown']}."


def annotate_blackboard_manifest(
    board: Blackboard, interpreter_judge: InterpreterJudge | None = None
) -> AnnotationResult | None:
    """Annotate `board.manifest` in place; None when there is nothing to judge. Fails soft.

    The CodeQL reviewer hands over the judge it already built for the stdlib
    scan; otherwise one is made when the interpreter changed.
    """
    manifest = board.manifest
    if manifest is None or not (manifest.occurrences or manifest.test_occurrences):
        return None
    spec = board.spec
    try:
        surfaces = surfaces_for(spec.ecosystem, spec.python_version)
        judge = interpreter_judge or interpreter_judge_for(spec)
        replaced = _replaced_packages(spec)
        annotator = ApiStatusAnnotator(surfaces, judge)
        result = annotator.annotate(manifest, spec.sbom_diff, replaced) if manifest.occurrences else None
        test_rows = _annotated_test_rows(annotator, manifest, spec.sbom_diff, replaced)
    except Exception as exc:  # the manifest is still usable without status
        logger.warning("Manifest annotation failed; rows stay unknown: %s", exc)
        return None
    annotated = result.manifest if result is not None else manifest
    board.manifest = annotated.model_copy(update={"test_occurrences": test_rows})
    return result


def _replaced_packages(spec: MigrationSpec) -> list[str]:
    """What a substitution replaces, in the names manifest rows carry.

    A Maven row is labelled with the Java package it was scanned under (`com.alibaba.fastjson`),
    which cannot be derived from the artifact's `group:artifact`; for a substitution every
    scanned package belongs to the outgoing libraries.
    """
    if spec.migration_type != "substitution":
        return []
    if spec.ecosystem == "maven":
        return [*spec.source_libraries, *(spec.scan_prefixes or [])]
    return list(spec.source_libraries)


def _annotated_test_rows(
    annotator: ApiStatusAnnotator, manifest: OccurrenceManifest, sbom_diff: SBOMDiff, replaced: Iterable[str]
) -> list[CodeOccurrence]:
    """Test-harness rows are judged like production rows but kept out of the production figures."""
    if not manifest.test_occurrences:
        return []
    shadow = OccurrenceManifest(occurrences=manifest.test_occurrences, search_summary="", empty=False)
    return annotator.annotate(shadow, sbom_diff, replaced).manifest.occurrences


def status_fields(result: AnnotationResult | None, target_root: str | None = None) -> dict:
    """The status figures every `run_code_reviewer` response carries, whichever reviewer ran."""
    if result is None:
        return {
            "api_status": None, "removed_members": [], "surface_unavailable_packages": [],
            "signature_changes": 0,
        }
    return {
        "api_status": result.totals,
        "removed_members": result.removed_members(target_root),
        "surface_unavailable_packages": result.unavailable_packages,
        "signature_changes": result.signature_changes,
    }
