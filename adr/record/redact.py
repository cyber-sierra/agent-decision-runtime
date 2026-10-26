"""Strip secrets before anything is written to the record or exported."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

REDACTED = "[REDACTED]"

_WHOLE_MATCH: tuple[str, ...] = (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
    r"\bsk-ant-[A-Za-z0-9_\-]{20,}",
    r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\bgh[pousr]_[A-Za-z0-9]{36,}\b",
    r"\bgithub_pat_[A-Za-z0-9_]{50,}\b",
    r"\bxox[abposr]-[A-Za-z0-9\-]{10,}",
    r"\bAIza[0-9A-Za-z_\-]{35}\b",
    r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}",
)

# key=value, key: value and "key": "value" for secret-looking key names. Group 1
# (the key and separator) is kept; the value is redacted.
_KEY_VALUE = re.compile(
    r"(?i)((?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)"
    r"[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]{4,}"
)


class Redactor:
    def __init__(self, extra_patterns: Iterable[str] = ()) -> None:
        self._whole = [re.compile(p) for p in (*_WHOLE_MATCH, *extra_patterns)]

    def __call__(self, text: str) -> str:
        for pattern in self._whole:
            text = pattern.sub(REDACTED, text)
        return _KEY_VALUE.sub(lambda m: m.group(1) + REDACTED, text)

    def dumps(self, obj: Any, **kwargs: Any) -> str:
        """JSON with every string value redacted. Redacting the JSON text instead
        would eat the backslash before an escaped quote and break the JSON."""
        return json.dumps(self._tree(obj), **kwargs)

    def _tree(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: self._tree(v) for k, v in obj.items()}
        if isinstance(obj, list | tuple):
            return [self._tree(v) for v in obj]
        if obj is None or isinstance(obj, bool | int | float):
            return obj
        return self(obj if isinstance(obj, str) else str(obj))


default_redactor = Redactor()
