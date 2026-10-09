from typing import Literal, Sequence

from pydantic import BaseModel, create_model

from .api_migration_note import ApiMigrationNote


class ResearchDigest(BaseModel):
    """Web-search subagent structured output (not stored whole on the blackboard)."""

    notes: list[ApiMigrationNote]
    summary: str


def research_digest_for(packages: Sequence[str]) -> type[ResearchDigest]:
    """A ResearchDigest whose notes may only name `packages`.

    A substitution's libraries are chosen by the developer; the web's usual answer may be
    another one (Gemini kept recommending authlib for tweepy). As an enum in the answer's tool
    schema the allowed names are visible to the model, and a note on another library fails
    validation, which is sent back to the model to correct.
    """
    allowed = Literal[tuple(packages)]  # type: ignore[valid-type]
    note = create_model("ApiMigrationNote", __base__=ApiMigrationNote, package_name=(allowed, ...))
    return create_model("ResearchDigest", __base__=ResearchDigest, notes=(list[note], ...))
