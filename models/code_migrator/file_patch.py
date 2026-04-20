from pydantic import BaseModel, field_validator


class FilePatch(BaseModel):
    file_path: str
    unified_diff: str
    new_content: str
    occurrences_addressed: list[str]
    rationale: str

    @field_validator("occurrences_addressed", mode="before")
    @classmethod
    def coerce_occurrences_to_strings(cls, v: object) -> list[str]:
        """Accept CodeOccurrence dicts (from the migrator) or plain strings."""
        if not isinstance(v, list):
            return v  # let Pydantic surface the type error
        return [
            item.get("snippet", str(item)) if isinstance(item, dict) else str(item)
            for item in v
        ]
    
    