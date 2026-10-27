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
    r"\bglpat-[A-Za-z0-9_\-]{20,}",
    r"\bnpm_[A-Za-z0-9]{36}\b",
    r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",
)

# Secret-looking key names. A key ending in "token" counts when its value isn't
# only digits, so `access_token` and `"id_token": "..."` go but `max_tokens: 4096`,
# `token_count` and `tokenizer` stay. Possessive matches stop the digit check
# from backtracking into the spaces.
_KEY = (
    r"(?:\w*(?:password|passwd|secret|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|credential)\w*|\w*token(?=[\"']?\s*+[:=]\s*+[\"']?+(?!\d+\b)))"
)
# The key and separator (group 1) are kept; the value is redacted. A quoted value
# is redacted up to its closing quote, so a passphrase with spaces goes whole.
_QUOTED_VALUE = re.compile(rf"(?i)(\b{_KEY}[\"']?\s*[:=]\s*([\"']))[^\"'\n]{{4,}}?(?=\2)")
_KEY_VALUE = re.compile(rf"(?i)(\b{_KEY}[\"']?\s*[:=]\s*)(?![\"'])[^\s\"',}}]{{4,}}")
# Authorization: Bearer <token>, --password hunter22, and user:pass@ in a URL.
# A bearer token needs a digit or symbol, so prose like "bearer authentication"
# stays; Basic and token schemes count only in an Authorization header.
_AUTH_SCHEME = re.compile(
    r"(?i)(\bbearer\s+(?=[A-Za-z]*[\d._~+/=\-])|\bauthorization:\s*(?:basic|token|bearer)\s+)"
    r"[A-Za-z0-9._~+/=\-]{8,}"
)
_CLI_FLAG = re.compile(r"(?i)(--(?:password|passwd|token|api-key|secret)(?:=|\s+))[^\s\"']{4,}")
_URL_PASSWORD = re.compile(r"(://[^:/\s@]*:)[^@\s/]+(?=@)")
# curl -u user:password (and --user): the user stays, the password goes.
_USER_FLAG = re.compile(r"((?:^|\s)(?:-u|--user)[=\s]+[^\s:\"']+:)[^\s\"']+")


class Redactor:
    def __init__(self, extra_patterns: Iterable[str] = ()) -> None:
        self._whole = [re.compile(p) for p in (*_WHOLE_MATCH, *extra_patterns)]

    def __call__(self, text: str) -> str:
        for pattern in self._whole:
            text = pattern.sub(REDACTED, text)
        for pattern in (
            _QUOTED_VALUE,
            _KEY_VALUE,
            _AUTH_SCHEME,
            _CLI_FLAG,
            _URL_PASSWORD,
            _USER_FLAG,
        ):
            text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
        return text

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
