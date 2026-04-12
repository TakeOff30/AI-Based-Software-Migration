from pydantic import BaseModel


class FilePatch(BaseModel):
    file_path: str
    unified_diff: str
    new_content: str
    occurrences_addressed: list[str]
    rationale: str
    
    