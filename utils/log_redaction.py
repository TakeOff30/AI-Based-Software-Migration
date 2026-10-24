"""Keep credentials out of the logs.

Some registries only accept their key as a query parameter (Libraries.io), and HTTP
clients log full URLs at INFO (httpx). Redacting at the logging layer fixes every such
leak at once, rather than relying on each call site to format its own messages carefully.
"""

from __future__ import annotations

import logging
import re
from typing import Any

#: Query parameters and header-ish fields whose value must never be logged.
_SENSITIVE = ("api_key", "apikey", "access_token", "token", "key")

_PATTERNS = [
    re.compile(rf"\b((?:{name})=)[^&\s\"']+", re.IGNORECASE) for name in _SENSITIVE
]
_BEARER = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)

REDACTED = "<redacted>"

_installed = False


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


def install_secret_redaction() -> None:
    """Rewrite every log record with secrets masked, whichever logger or handler it reaches.

    A record factory covers handlers added later and loggers that do not propagate to the
    root, which a filter on the root's handlers at install time would miss. Installing twice
    is a no-op.
    """
    global _installed
    if _installed:
        return

    make_record = logging.getLogRecordFactory()

    def redacting_factory(*args, **kwargs) -> logging.LogRecord:
        record = make_record(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:
            # A malformed call must still reach the handler, which reports it.
            return record
        redacted = redact(message)
        if redacted != message:
            record.msg, record.args = redacted, None
        return record

    logging.setLogRecordFactory(redacting_factory)
    _installed = True
