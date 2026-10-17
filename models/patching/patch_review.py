from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel


class PatchReviewItem(BaseModel):
    file_path: str
    decision: Literal["approve", "revise"]
    scope_ok: bool
    minimal_ok: bool
    prec_risks: list[str] = []
    revise_instructions: str | None = None
    #: Required to approve a test file: what the edit changes and why it migrates harness code, not a stand-in.
    rationale: str | None = None


class PatchReview(BaseModel):
    items: list[PatchReviewItem]
    batch_decision: Literal["approve", "revise", "abort"]
    reviewer_summary: str

    def unexplained_test_approvals(self, is_test_file: Callable[[str], bool]) -> list[str]:
        """Approved test files without a rationale; the reviewer's answer is refused until each has one."""
        return [
            item.file_path
            for item in self.items
            if item.decision == "approve" and is_test_file(item.file_path) and not (item.rationale or "").strip()
        ]
