from pydantic import BaseModel

class SBOMComponent(BaseModel):
    name: str
    version: str
    purl: str | None = None
    licenses: list[str] = []
    direct: bool | None = None
