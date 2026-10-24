from pydantic import BaseModel
from typing import Literal


class PatchResult(BaseModel):
    file_path: str | None = None
    status: Literal["applied", "skipped", "failed", "rejected"]
    error: str | None = None
    bytes_written: int | None = None
