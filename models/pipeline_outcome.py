"""What one pipeline run hands back to callers such as the benchmark runner."""

from __future__ import annotations

from pydantic import BaseModel

from .code_retriever import OccurrenceManifest
from .outcome import MigrationOutcome


class PipelineOutcome(BaseModel):
    outcome: MigrationOutcome | None
    occurrence_manifest: OccurrenceManifest | None = None
    duration_seconds: float = 0.0

    @property
    def succeeded(self) -> bool:
        return self.outcome is not None and self.outcome.status == "success"

    @property
    def iterations(self) -> int:
        return self.outcome.fixer_iterations if self.outcome else 0
