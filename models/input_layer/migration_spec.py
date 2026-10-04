from pydantic import BaseModel, model_validator
from typing import Literal, Optional
from .sbom import SBOM
from .sbom_diff import SBOMDiff
from pathlib import Path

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

    # Caps how many validation reports may be emitted before the pipeline stops retrying
    # (see migration.max_retries in pipeline.toml).
    max_retries: int = 5

    # library-substitution fields (type='substitution')
    source_library: str | None = None
    target_library: str | None = None
    
    @model_validator(mode="after")
    def validate_type_specific_fields(self) -> "MigrationSpec":
        if self.migration_type == "substitution":
            if self.source_library is None or self.target_library is None:
                raise ValueError(
                    "source_library and target_library are required "
                    "when migration_type='substitution'"
                )
        return self