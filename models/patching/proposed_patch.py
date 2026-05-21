from pydantic import BaseModel, field_validator


class ProposedPatch(BaseModel):
    file_path: str
    unified_diff: str
    occurrence_ids: list[str]
    rationale: str

    @field_validator("occurrence_ids", mode="before")
    @classmethod
    def coerce_occurrence_ids(cls, value: object) -> list[str]:
        if not isinstance(value, list):
            return value  # type: ignore[return-value]
        out: list[str] = []
        for item in value:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and "id" in item:
                out.append(str(item["id"]))
            else:
                out.append(str(item))
        return out
