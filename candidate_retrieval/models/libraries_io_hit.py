from pydantic import BaseModel, Field


class LibrariesIoHit(BaseModel):
    name: str
    platform: str = "pypi"
    rank: int | None = None
    source_url: str | None = None
