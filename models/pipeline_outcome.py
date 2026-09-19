from pydantic import BaseModel

from .code_retriever import OccurrenceManifest
from .migration_validator import ValidationReport


class PipelineOutcome(BaseModel):
    """What one `run_pipeline` call produced, for callers that report on it."""

    validation_report: ValidationReport | None = None
    occurrence_manifest: OccurrenceManifest | None = None
    duration_seconds: float

    @property
    def succeeded(self) -> bool:
        return self.validation_report is not None and self.validation_report.next_action == "success"

    @property
    def iterations(self) -> int:
        return self.validation_report.iteration if self.validation_report else 0
