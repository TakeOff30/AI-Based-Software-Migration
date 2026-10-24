from pydantic import BaseModel, Field

from .proposed_patch import ProposedPatch


class ProposedPatchBatch(BaseModel):
    patches: list[ProposedPatch]
    wave_id: int
    fixer_summary: str | None = None
    api_mappings: dict[str, str] = Field(default_factory=dict)
    undefined_names: dict[str, dict[str, int]] = Field(default_factory=dict)
