from pathlib import Path
from pydantic import BaseModel, computed_field
from .patch_result import PatchResult


class ExecutionReport(BaseModel):
    results: list[PatchResult]
    iteration: int

    @computed_field
    @property
    def all_applied(self) -> bool:
        """True only if every patch was successfully written."""
        return all(r.status == "applied" for r in self.results)
    
    @computed_field
    @property
    def failed_files(self) -> list[Path]:
        """Files that could not be written."""
        return [r.file_path for r in self.results if r.status == "failed"]