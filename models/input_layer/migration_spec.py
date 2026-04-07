from pydantic import BaseModel, model_validator
from typing import Literal
from .sbom import SBOM
from .sbom_diff import SBOMDiff
from pathlib import Path

class MigrationSpec(BaseModel):
    migration_type: Literal["version", "substitution"]
    
    source_sbom: SBOM
    target_sbom: SBOM
    sbom_diff: SBOMDiff
    
    source_repo_path: Path
    target_repo_path: Path
    
    test_command: str
    python_version: str
    
    max_retries: int = 5
    
    # version-migration fields (type='version')
    library_name: str | None = None

    # library-substitution fields (type='substitution')
    source_library: str | None = None
    target_library: str | None = None
    
    @model_validator(mode="after")
    def validate_type_specific_fields(self) -> "MigrationSpec":
        if self.migration_type == "version" and self.library_name is None:
            raise ValueError("library_name is required when migration_type='version'")
        if self.migration_type == "substitution":
            if self.source_library is None or self.target_library is None:
                raise ValueError(
                    "source_library and target_library are required "
                    "when migration_type='substitution'"
                )
        return self