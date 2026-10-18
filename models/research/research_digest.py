import re
import sys
from typing import Collection, Literal, Sequence

from pydantic import BaseModel, create_model

from .api_migration_note import ApiMigrationNote


class ResearchDigest(BaseModel):
    """Web-search subagent structured output (not stored whole on the blackboard)."""

    notes: list[ApiMigrationNote]
    summary: str

    def accept(self) -> tuple["ResearchDigest", str]:
        """The digest to keep and what the answer tool tells the model beyond "recorded"."""
        return self, ""


_IMPORTED = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", re.MULTILINE)
_MODULE_PATH = re.compile(r"^([a-z_]\w*)\.")


def _modules_used(note: ApiMigrationNote) -> set[str]:
    """Top-level modules the note's ``example`` imports and its dotted ``new_api`` starts with.

    A ``new_api`` that starts with a class name (``Client.sign``) names no module.
    """
    used = set(_IMPORTED.findall(note.example or ""))
    if match := _MODULE_PATH.match(note.new_api or ""):
        used.add(match.group(1))
    return used


def research_digest_for(packages: Sequence[str], modules: Collection[str]) -> type[ResearchDigest]:
    """A ResearchDigest for a substitution: notes name only `packages` and use only their `modules`.

    The developer chose the libraries; the web's usual answer may be another one (Gemini kept
    recommending authlib for tweepy).

    ```
    package_name not in packages                     -> validation error, back to the model
    new_api / example uses a module outside modules  -> accept() drops the note and names it
      and the standard library
    ```

    The enum is visible to the model in the answer's tool schema. The module check exists
    because Gemini filed `authlib.integrations.httpx_client.OAuth1Client` under package
    "oauthlib"; it drops the note rather than refusing the digest, because refusing lost the
    digest's valid notes when the model resubmitted the same answer.
    """
    usable = frozenset(modules) | frozenset(sys.stdlib_module_names)
    chosen = ", ".join(packages)
    imports = ", ".join(dict.fromkeys(modules))
    note_model = create_model(
        "ApiMigrationNote", __base__=ApiMigrationNote, package_name=(Literal[tuple(packages)], ...)  # type: ignore[valid-type]
    )

    class ResearchDigest(_ResearchDigest):  # the answer tool is named after the class
        notes: list[note_model]  # type: ignore[valid-type]

        def accept(self) -> tuple["ResearchDigest", str]:
            kept, dropped = [], []
            for note in self.notes:
                outside = sorted(_modules_used(note) - usable)
                if outside:
                    dropped.append(f"{note.new_api or note.old_api or note.package_name} (uses {', '.join(outside)})")
                else:
                    kept.append(note)
            if not dropped:
                return self, ""
            return self.model_copy(update={"notes": kept}), (
                f"{len(dropped)} notes were dropped because they use modules the project does not "
                f"have: {'; '.join(dropped)}. Use only {chosen} (import {imports}) and the standard library."
            )

    return ResearchDigest


_ResearchDigest = ResearchDigest
