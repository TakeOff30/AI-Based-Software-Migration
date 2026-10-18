"""What one pipeline run hands back to callers such as the benchmark runner."""

from __future__ import annotations

from collections import Counter
from typing import Any

from pydantic import BaseModel, Field, computed_field

from .code_retriever import OccurrenceManifest
from .outcome import MigrationOutcome
from .testing import TestEditRecord


class PipelineOutcome(BaseModel):
    outcome: MigrationOutcome | None
    #: The reviewer's manifest (before any post-apply rescan replaced it on the blackboard).
    occurrence_manifest: OccurrenceManifest | None = None
    #: `removed` members still used after the last rescan; None when no rescan ran.
    remaining_removed: int | None = None
    duration_seconds: float = 0.0
    test_edit_policy: str = "forbid"
    #: Every test-file patch the test-edit gate saw, in order.
    test_edits: list[TestEditRecord] = Field(default_factory=list)
    #: What a harness other than the pipeline records about itself (Gemini CLI: version, image id,
    #: declared tools, sampling seen in its telemetry).
    harness_metadata: dict[str, Any] = Field(default_factory=dict)

    @computed_field
    @property
    def test_edit_summary(self) -> dict:
        """Counts the case study reports: verdicts, distinct edited files, rejection reasons."""
        verdicts = Counter(record.verdict for record in self.test_edits)
        return {
            "edited_files": len({r.file_path for r in self.test_edits if r.verdict == "accepted"}),
            "accepted": verdicts["accepted"],
            "rejected": verdicts["rejected"],
            "forbidden": verdicts["forbidden"],
            "by_reason": dict(Counter(reason for r in self.test_edits for reason in r.reasons)),
        }

    @property
    def succeeded(self) -> bool:
        return self.outcome is not None and self.outcome.status == "success"

    @property
    def iterations(self) -> int:
        return self.outcome.fixer_iterations if self.outcome else 0
