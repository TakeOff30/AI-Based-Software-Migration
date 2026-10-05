"""Keep credentials out of saved prompts and logs.

Some registries only accept their key as a query parameter, and prompts can quote
request URLs or headers. Every text the case study publishes goes through `redact`.
"""

from __future__ import annotations

import re
from typing import Any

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


def redact_data(value: Any) -> Any:
    """`redact` every string inside a JSON-like value.

    Redact before serializing: on the serialized text a pattern can consume the backslash
    of an escaped quote and leave invalid JSON behind.
    """
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: redact_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_data(item) for item in value]
    return value
