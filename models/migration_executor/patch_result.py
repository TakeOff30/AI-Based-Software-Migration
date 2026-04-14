from pydantic import BaseModel, model_validator
from pathlib import Path
from typing import Literal

class PatchResult(BaseModel):
    # None is allowed for the "no patches" sentinel result (status="skipped", no file written)
    # str rather than Path so the model serialises to plain JSON without custom encoders.
    file_path: str | None = None
    status: Literal["applied", "skipped", "failed"]
    error: str | None = None
    bytes_written: int | None = None

    @model_validator(mode="after")
    def check_not_test_file(self) -> "PatchResult":
        """Defensive check — path guard should have fired before this model is created."""
        if self.file_path is None:
            return self
        name = Path(self.file_path).name
        if name.startswith("test_") or name.endswith("_test.py"):
            raise ValueError(
                f"PatchResult created for test file {self.file_path}. "
                "MigrationExecutor path guard must reject test files before this point."
            )
        return self