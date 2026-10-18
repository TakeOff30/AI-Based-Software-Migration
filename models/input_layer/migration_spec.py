from pydantic import BaseModel, Field, model_validator
from typing import Literal, Optional
from .sbom import SBOM
from .sbom_diff import SBOMDiff
from pathlib import Path, PurePosixPath

def _canonical(distribution: str) -> str:
    return distribution.strip().lower().replace("_", "-").replace(".", "-")


class MigrationSpec(BaseModel):
    migration_type: Literal["version", "substitution"]

    # Package ecosystem of the repository: selects the CodeQL pack, the test-path
    # rule and which source files count as migratable.
    ecosystem: Literal["pypi", "maven"] = "pypi"

    # Whether the migrator may edit test files. "forbid" refuses every test patch;
    # "harness_only" applies it and reverts it unless the test oracle (names, asserts,
    # expected values, skips) is preserved. See graph/test_edit_gate.py.
    test_edit_policy: Literal["forbid", "harness_only"] = "forbid"

    # source_sbom: SBOM
    # target_sbom: SBOM
    sbom_diff: SBOMDiff

    source_repo_path: Path
    target_repo_path: Path

    # Docker image the tests run in (the case study's subject image). The target libraries of a
    # substitution are read from it before the migration starts (graph/target_library_node.py);
    # without it `python_executable` is used, and without both they are not read.
    environment_image: str | None = None
    #: Stop with TargetInspectionError instead of a note when the target libraries cannot be read (the case study).
    require_target_inspection: bool = False

    # Path to the Python interpreter inside the target project's venv.
    # Pre-built by pipeline_setup before the pipeline starts so graph nodes never
    # need to install packages themselves.
    python_executable: Optional[Path] = None

    test_command: str
    #: Wall-clock cap for one run of `test_command`. Large suites need more than the default.
    test_timeout_s: int = 120
    python_version: str

    # CodeQL prefixes to scan for occurrences: import roots for pypi, package prefixes
    # for maven. When None they are derived from the SBOM diff (pypi only).
    scan_prefixes: list[str] | None = None

    # Repo-relative directories the migration covers. The CodeQL scan reports only
    # sites under them; None means the whole repository.
    scan_paths: list[str] | None = None

    # Test command for the retry rounds after an apply; None reuses `test_command`.
    # A study can make it stop early (pytest --maxfail) while the baseline and the
    # final check run the full suite.
    round_test_command: str | None = None

    # Caps how many validation reports may be emitted before the pipeline stops retrying
    # (see migration.max_retries in pipeline.toml).
    max_retries: int = 5

    # library-substitution fields (type='substitution'): the bundle of libraries that
    # goes and the bundle the developer picked to replace it, e.g. requests +
    # requests-oauthlib -> httpx + oauthlib. The orchestrator is told this pairing.
    source_libraries: list[str] = Field(default_factory=list)
    target_libraries: list[str] = Field(default_factory=list)

    # Import roots of the target libraries as installed (any-llm-sdk -> any_llm), resolved from the
    # distribution's top_level.txt / RECORD in the test image; empty when nobody resolved them.
    target_import_roots: list[str] = Field(default_factory=list)

    # Repo-relative paths (files or directories) the test-edit gate refuses under every policy.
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