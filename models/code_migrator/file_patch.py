from pathlib import Path
from pydantic import BaseModel


class FilePatch(BaseModel):
    file_path: Path
    unified_diff: str
    new_content: str
    occurrences_addressed: list[str]
    rationale: str
    
    