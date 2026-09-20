import re
import sys
from pathlib import Path

from unidiff import LINE_TYPE_ADDED, LINE_TYPE_REMOVED, PatchSet, PatchedFile
from models.input_layer.sbom_diff import INTERPRETER_PACKAGE
from models import SBOM, SBOMComponent, SBOMDiff
from utils.code_retrieval import import_name_for

_PINNED_RE = re.compile(r'^([\w\-\.]+)==([^\s]+)')
_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")


def _requirements_basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _is_production_requirements_file(patch_file: PatchedFile) -> bool:
    """Only the runtime lockfile name `requirements.txt`, not dev/test extras files."""
    return _requirements_basename(patch_file.path) == "requirements.txt"


def _parse_removed_pinned_deps(patch_file: PatchedFile) -> dict[str, str]:
    versions: dict[str, str] = {}
    for hunk in patch_file:
        for line in hunk:
            if line.line_type != LINE_TYPE_REMOVED:
                continue
            match = _PINNED_RE.match(line.value.strip())
            if match:
                versions[match.group(1)] = match.group(2)
    return versions


def _parse_added_requirement_names(patch_file: PatchedFile) -> set[str]:
    names: set[str] = set()
    for hunk in patch_file:
        for line in hunk:
            if line.line_type != LINE_TYPE_ADDED:
                continue

            raw = line.value.strip()
            if not raw or raw.startswith("#") or raw.startswith("-"):
                continue

            match = _REQ_NAME_RE.match(raw)
            if match:
                names.add(match.group(1))
    return names


def _normalize_pypi_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def _canonical_key_for_package(name: str, freeze: dict[str, str]) -> str | None:
    """Resolve a benchmark module name to a pinned distribution.

    `related_modules` mixes distribution names (`scikit-learn`) with import roots
    (`discord` for the `discord.py` pin), so a miss on the distribution name is
    retried against each pin's import root.
    """
    target = _normalize_pypi_name(name)
    for key in freeze:
        if _normalize_pypi_name(key) == target:
            return key

    module = name.strip().lower()
    for key in freeze:
        if import_name_for(key).lower() == module:
            return key
    return None


def _parse_related_modules(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [chunk.strip() for chunk in raw.split(",") if chunk.strip()]


def _has_builtin_related_module(raw_related_modules: list[str]) -> bool:
    """`builtin` is the benchmark's label; a bare stdlib name (`asyncio`) means the same."""
    for module in raw_related_modules:
        name = module.strip()
        if name.lower() == "builtin" or name in sys.stdlib_module_names:
            return True
    return False


def _select_related_runtime_keys(
    task: dict,
    resolved_target_versions: dict[str, str],
) -> list[str]:
    """
    Use benchmark-provided related modules as the authoritative list of changed
    runtime dependencies: every module that resolves to a pin is kept, in order.

    The gold patches confirm this is the right scope: `byt3-m3/connector` lists
    pysnmp, marshmallow and netmiko and changes all three. Modules with no pin
    (`builtin`, stdlib names) are handled by the caller.
    """
    related = _parse_related_modules(task.get("related_modules"))
    selected: list[str] = []
    for module_name in related:
        key = _canonical_key_for_package(module_name, resolved_target_versions)
        if key is not None and key not in selected:
            selected.append(key)
    return selected


def parse_target_versions(dep_versions: str) -> dict[str, str]:
    versions: dict[str, str] = {}
    for line in dep_versions.splitlines():
        match = _PINNED_RE.match(line.strip())
        if match:
            versions[match.group(1)] = match.group(2)
    return versions


def extract_source_versions(patch: str) -> dict[str, str]:
    versions: dict[str, str] = {}
    for patch_file in PatchSet(patch):
        if _is_production_requirements_file(patch_file):
            versions.update(_parse_removed_pinned_deps(patch_file))
    return versions


def extract_added_requirement_names(patch: str) -> set[str]:
    names: set[str] = set()
    for patch_file in PatchSet(patch):
        if _is_production_requirements_file(patch_file):
            names.update(_parse_added_requirement_names(patch_file))
    return names


def _canonicalize_source_versions(
    source_versions: dict[str, str],
    resolved_target_versions: dict[str, str],
) -> dict[str, str]:
    canonical: dict[str, str] = {}
    for name, version in source_versions.items():
        key = _canonical_key_for_package(name, resolved_target_versions) or name
        canonical[key] = version
    return canonical


def _select_target_versions_from_requirements_patch(
    patch: str,
    source_versions: dict[str, str],
    resolved_target_versions: dict[str, str],
) -> dict[str, str]:
    added_requirement_names = extract_added_requirement_names(patch)
    raw_touched = set(source_versions) | added_requirement_names
    selected: dict[str, str] = {}
    for name in raw_touched:
        key = _canonical_key_for_package(name, resolved_target_versions)
        if key is not None:
            selected[key] = resolved_target_versions[key]
    return selected


def build_synthetic_sbom(versions: dict[str, str]) -> SBOM:
    sbom_components: list[SBOMComponent] = []
    for name, version in versions.items():
        sbom_component = SBOMComponent(name=name, version=version, purl=f"pkg:pypi/{name}@{version}")
        sbom_components.append(sbom_component)
    return SBOM(
        components=sbom_components
    )


def build_sbom_diff_from_task(
    task: dict,
    *,
    benchmark_repo_root: Path | None = None,
) -> SBOMDiff:
    """
    Build a compact SBOM diff focused on actual changed runtime dependencies.
    For benchmark tasks, `related_modules` is treated as authoritative.
    """
    del benchmark_repo_root

    patch = task.get("patch", "")
    resolved_target_versions = parse_target_versions(task["dependency_versions"])
    source_versions = extract_source_versions(patch)
    source_versions_canon = _canonicalize_source_versions(source_versions, resolved_target_versions)

    related_modules = _parse_related_modules(task.get("related_modules"))
    selected_related_keys: list[str] = []
    if related_modules:
        selected_related_keys = _select_related_runtime_keys(task, resolved_target_versions)
    if selected_related_keys:
        target_versions: dict[str, str] = {
            key: resolved_target_versions[key] for key in selected_related_keys
        }
        source_for_target: dict[str, str] = {
            key: source_versions_canon.get(key, "unknown") for key in selected_related_keys
        }
    else:
        added_requirement_names = extract_added_requirement_names(patch)
        target_versions = _select_target_versions_from_requirements_patch(
            patch, source_versions, resolved_target_versions
        )
        added_canonical = {
            k
            for nm in added_requirement_names
            if (k := _canonical_key_for_package(nm, resolved_target_versions)) is not None
        }
        source_for_target: dict[str, str] = {}
        for key in target_versions:
            if key in source_versions_canon:
                source_for_target[key] = source_versions_canon[key]
            elif key not in added_canonical:
                source_for_target[key] = "unknown"
        # A pin dropped from the target lockfile only shows up as `removed` if the
        # source SBOM still lists it.
        for key, version in source_versions_canon.items():
            if key not in resolved_target_versions:
                source_for_target[key] = version

    # `builtin` means stdlib breakage on the new interpreter, alone or next to a
    # library change; the diff carries the interpreter bump in both cases.
    if _has_builtin_related_module(related_modules) and task.get("migration_target_version"):
        target_versions[INTERPRETER_PACKAGE] = task["migration_target_version"]
        source_for_target[INTERPRETER_PACKAGE] = task.get("reproduction_target_version", "unknown")

    source_sbom = build_synthetic_sbom(source_for_target)
    target_sbom = build_synthetic_sbom(target_versions)

    return SBOMDiff.compute(source_sbom=source_sbom, target_sbom=target_sbom)