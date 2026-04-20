import re
from unidiff import PatchSet, PatchedFile, LINE_TYPE_REMOVED
from models import SBOM, SBOMComponent, SBOMDiff

_PINNED_RE = re.compile(r'^([\w\-\.]+)==([^\s]+)')
_REQUIREMENTS_FILES = ("requirements.txt", "requirements_dev.txt")


def _is_requirements_file(patch_file: PatchedFile) -> bool:
    return any(name in patch_file.path for name in _REQUIREMENTS_FILES)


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
        if _is_requirements_file(patch_file):
            versions.update(_parse_removed_pinned_deps(patch_file))
    return versions

def build_synthetic_sbom(versions: dict[str, str]) -> SBOM:
    sbom_components: list[SBOMComponent] = []
    for name, version in versions.items():
        sbom_component = SBOMComponent(name=name, version=version, purl=f"pkg:pypi/{name}@{version}")
        sbom_components.append(sbom_component)
    return SBOM(
        components=sbom_components
    )
    
def build_sbom_diff_from_task(task: dict) -> SBOMDiff:
    source_versions = extract_source_versions(task["patch"])
    target_versions = parse_target_versions(task["dependency_versions"])
    source_sbom = build_synthetic_sbom(source_versions)
    target_sbom = build_synthetic_sbom(target_versions)
    
    return SBOMDiff.compute(source_sbom=source_sbom, target_sbom=target_sbom)