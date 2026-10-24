from pydantic import BaseModel, Field, model_validator
from typing import Literal, Optional
from .sbom import SBOM
from .sbom_diff import SBOMDiff
from pathlib import Path, PurePosixPath

def _canonical(distribution: str) -> str:
    return distribution.strip().lower().replace("_", "-").replace(".", "-")


class MigrationSpec(BaseModel):
    migration_type: Literal["version", "substitution"]

    ecosystem: Literal["pypi", "maven"] = "pypi"

    test_edit_policy: Literal["forbid", "harness_only"] = "forbid"

    sbom_diff: SBOMDiff

    source_repo_path: Path
    target_repo_path: Path

    environment_image: str | None = None
    require_target_inspection: bool = False

    python_executable: Optional[Path] = None

    test_command: str
    test_timeout_s: int = 120
    python_version: str

    scan_prefixes: list[str] | None = None

    scan_paths: list[str] | None = None

    round_test_command: str | None = None

    max_retries: int = 5

    source_libraries: list[str] = Field(default_factory=list)
    target_libraries: list[str] = Field(default_factory=list)

    target_import_roots: list[str] = Field(default_factory=list)

    protected_test_paths: list[str] = Field(default_factory=list)
    
    @model_validator(mode="after")
    def scan_paths_stay_inside_the_repository(self) -> "MigrationSpec":
        for entry in self.scan_paths or []:
            path = PurePosixPath(entry)
            if path.is_absolute() or ".." in path.parts or not path.parts:
                raise ValueError(f"scan_paths entry {entry!r} must be a relative path inside the repository")
        return self

    def covers(self, relative_path: str) -> bool:
        """Whether a repo-relative path lies inside `scan_paths`."""
        if not self.scan_paths:
            return True
        parts = PurePosixPath(relative_path).parts
        return any(parts[: len(PurePosixPath(d).parts)] == PurePosixPath(d).parts for d in self.scan_paths)

    def target_library_versions(self) -> dict[str, str]:
        """Version each target library has in the target SBOM; libraries the diff does not list are left out."""
        diff = self.sbom_diff
        versions = {**diff.promoted, **diff.added, **{name: c.to_version for name, c in diff.upgraded.items()}}
        canonical = {_canonical(name): version for name, version in versions.items()}
        return {
            name: canonical[_canonical(name)] for name in self.target_libraries if _canonical(name) in canonical
        }

    @model_validator(mode="after")
    def validate_type_specific_fields(self) -> "MigrationSpec":
        if self.migration_type == "substitution":
            if not self.source_libraries or not self.target_libraries:
                raise ValueError(
                    "source_libraries and target_libraries are required "
                    "when migration_type='substitution'"
                )
        return self