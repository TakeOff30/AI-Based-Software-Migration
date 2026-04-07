from pathlib import Path
from pydantic import BaseModel
from .code_occurence import CodeOccurrence

class OccurrenceManifest(BaseModel):
    occurrences: list[CodeOccurrence]
    search_summary: str
    empty: bool
    
    @property
    def files_affected(self) -> list[Path]:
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
    def occurrences_by_file(self) -> dict[Path, list[CodeOccurrence]]:
        """Group occurrences by file path for efficient per-file processing."""
        result = {}
        
        for occurrence in self.occurrences:
            result.setdefault(occurrence.file_path, []).append(occurrence)
                
        return result