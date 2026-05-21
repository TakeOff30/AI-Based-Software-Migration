from typing import Literal

from pydantic import BaseModel


class PatchReviewItem(BaseModel):
    file_path: str
    decision: Literal["approve", "revise"]
    scope_ok: bool
    minimal_ok: bool
    prec_risks: list[str] = []
    revise_instructions: str | None = None


class PatchReview(BaseModel):
    items: list[PatchReviewItem]
    batch_decision: Literal["approve", "revise", "abort"]
    reviewer_summary: str
