from pydantic import BaseModel

class SBOMComponent(BaseModel):
    name: str
    version: str
    purl: str | None = None
    licenses: list[str] = []
    #: The project depends on it directly (it is in the root's `dependsOn`); None when the
    #: SBOM has no dependency graph.
    direct: bool | None = None
