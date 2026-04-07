from pathlib import Path
from pydantic import BaseModel, Field, computed_field
from .file_patch import FilePatch


class MigrationPlan(BaseModel):
    patches: list[FilePatch]
    iteration: int
    api_mappings: dict[str, str] = Field(default_factory=dict) # maps analogous apis between libraries/versions

    @computed_field
    @property
    def files_patched(self) -> list[Path]:
        return [p.file_path for p in self.patches]

    @computed_field
    @property
    def total_occurrences_addressed(self) -> int:
        return sum(len(p.occurrences_addressed) for p in self.patches)

