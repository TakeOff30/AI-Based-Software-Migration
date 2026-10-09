from typing import Literal

from pydantic import BaseModel

#: Whether the member still exists in the upgraded version of its package.
#: `unknown` also covers rows whose package surface could not be resolved.
ApiStatus = Literal["removed", "kept", "unknown"]


class CodeOccurrence(BaseModel):
    file_path: str
    line_start: int
    line_end: int
    snippet: str
    package_name: str
    api_call: str
    context_before: str | None = None
    context_after: str | None = None
    #: Short stable reference for fixer/reviewer briefs; glue may assign ``{file_path}:{line_start}``.
    id: str | None = None
    #: Dotted API path CodeQL resolved for the use (`django.conf.urls.url`); None when unknown.
    api_path: str | None = None
    api_status: ApiStatus = "unknown"
    #: Parameter change of a `kept` member between the two versions (`Loader` is now required).
    signature_change: str | None = None
