from typing import Literal

from pydantic import BaseModel


class ApiMigrationNote(BaseModel):
    package_name: str
    old_api: str | None = None
    new_api: str | None = None
    breaking_change: str
    #: How the new API is called, copied from the source page; the fixer edits from it.
    example: str | None = None
    source: str
    confidence: Literal["high", "medium", "low"] = "medium"
