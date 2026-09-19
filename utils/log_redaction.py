"""Keep credentials out of the logs.

Some registries only accept their key as a query parameter, and HTTP clients log
full URLs at INFO. Redacting at the logging layer fixes every such leak at once,
rather than relying on each call site to format its own messages carefully.
"""

from __future__ import annotations

import logging
import re

#: Query parameters and header-ish fields whose value must never be logged.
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


class SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if record.args:
            record.args = tuple(
                redact(arg) if isinstance(arg, str) else arg
                for arg in (record.args if isinstance(record.args, tuple) else (record.args,))
            )
        return True


def install_secret_redaction() -> None:
    """Attach the filter to every existing handler on the root logger."""
    filter_ = SecretRedactingFilter()
    root = logging.getLogger()
    for handler in root.handlers:
        handler.addFilter(filter_)
