"""Keep credentials out of saved prompts and logs.

Some registries only accept their key as a query parameter, and prompts can quote
request URLs or headers. Every text the case study publishes goes through `redact`.
"""

from __future__ import annotations

import re

#: Query parameters and header-ish fields whose value must never be written out.
_SENSITIVE = ("api_key", "apikey", "access_token", "token", "key")

_PATTERNS = [
    re.compile(rf"((?:{name})=)[^&\s\"']+", re.IGNORECASE) for name in _SENSITIVE
]
_BEARER = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)

REDACTED = "<redacted>"


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(rf"\1{REDACTED}", text)
    return _BEARER.sub(rf"\1{REDACTED}", text)
