from pydantic import BaseModel
from typing import Literal


class PatchResult(BaseModel):
    # None is allowed for the "no patches" sentinel result (status="skipped", no file written)
    # str rather than Path so the model serialises to plain JSON without custom encoders.
    file_path: str | None = None
    #: "rejected": the test-edit gate refused the patch or reverted it (see ``error``).
    status: Literal["applied", "skipped", "failed", "rejected"]
    error: str | None = None
    bytes_written: int | None = None
