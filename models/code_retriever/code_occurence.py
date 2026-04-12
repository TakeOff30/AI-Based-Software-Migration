from pydantic import BaseModel

class CodeOccurrence(BaseModel):
    file_path: str
    line_start: int
    line_end: int
    snippet: str
    package_name: str
    api_call: str
    context_before: str | None = None
    context_after: str | None = None