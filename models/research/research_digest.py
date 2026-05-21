from pydantic import BaseModel

from .api_migration_note import ApiMigrationNote


class ResearchDigest(BaseModel):
    """Web-search subagent structured output (not stored whole on the blackboard)."""

    notes: list[ApiMigrationNote]
    summary: str
