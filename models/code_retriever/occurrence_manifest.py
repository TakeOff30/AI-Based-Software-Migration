from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .code_occurence import CodeOccurrence
from .test_companion import TestCompanion


class OccurrenceManifest(BaseModel):
    occurrences: list[CodeOccurrence]
    #: Uses of the outgoing library inside test code (R_test). Collected only when the
    #: run lets the migrator edit test harness code; never counted in `occurrences`.
    test_occurrences: list[CodeOccurrence] = Field(default_factory=list)
    #: Test-imported packages that require a removed package; their test uses are in `test_occurrences`.
    test_companions: list[TestCompanion] = Field(default_factory=list)
    search_summary: str
    empty: bool
    coverage: Literal["complete", "partial"] = "partial"
    uncovered_packages: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_coverage_consistency(self) -> "OccurrenceManifest":
        if self.coverage == "complete" and self.uncovered_packages:
            raise ValueError(
                "uncovered_packages must be empty when coverage is 'complete'"
            )
        return self

    @property
    def files_affected(self) -> list[str]:
        affected = []

        for occurrence in self.occurrences:
            affected.append(occurrence.file_path)

        return list(dict.fromkeys(affected))
    
    @property
    def packages_found(self) -> dict[str, int]:
        """Count of occurrences per package."""
        counts = {}
        
        for occurence in self.occurrences:
            counts[occurence.package_name] = counts.get(occurence.package_name, 0) + 1
        
        return counts
        
    @property
    def occurrences_by_file(self) -> dict[str, list[CodeOccurrence]]:
        """Group occurrences by file path for efficient per-file processing."""
        result = {}
        
        for occurrence in self.occurrences:
            result.setdefault(occurrence.file_path, []).append(occurrence)
                
        return result