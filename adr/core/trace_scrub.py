"""Redact secrets and contact data from every exported span string.

When a user opts in with NETRA_TRACE_CONTENT=true, prompt and completion text leaves the machine in
a span. Each string on the span passes through here first. The patterns remove what identifies a
secret or a person's contact data: JWTs, bearer values, provider keys, URL credentials, presigned
query strings, emails, phone numbers, and values under keys such as ``password`` or ``api_key``.
They do not remove business text, numbers or ids.

The processor sits immediately before the exporting processor, so it sees the final span and no
later processor can add unscrubbed text. It is plain OpenTelemetry: nothing here is specific to
Netra. The Netra SDK's own ``enable_scrubbing`` stays off: it has no JWT pattern and rewrites every
email and 10-digit number.

``scrub_text`` uses only ``re``. The OpenTelemetry SDK is an optional extra, so it is imported when
a processor is built, not when this module loads.
"""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

REDACTED = "[REDACTED]"

_KEY_WORDS = r"password|passwd|secret|token|api[_-]?key|authorization|cookie|set-cookie"

# Order matters: the JWT pattern runs before the bearer one, so a bearer JWT reads
# `Bearer [REDACTED]`. Each entry is (compiled pattern, replacement).
PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        "[REDACTED_JWT]",
    ),
    (re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (
        re.compile(
            r"\bsk-[A-Za-z0-9_-]{16,}"
            r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
            r"|\bAKIA[0-9A-Z]{16}\b"
            r"|\bgh[pousr]_[A-Za-z0-9]{30,}"
            r"|\bAIza[0-9A-Za-z_-]{30,}"
        ),
        "[REDACTED_KEY]",
    ),
    (re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.IGNORECASE), r"\1[REDACTED]@"),
    # Presigned-URL credentials in a query string: a signed link is a bearer credential until it
    # expires.
    (
        re.compile(
            r"([?&](?:x-amz-(?:signature|credential|security-token)|awsaccesskeyid|signature|sig"
            r"|access[_-]?token|token)=)[^&\s\"'<>]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
    # Phone. Tighter than a bare digit run, which also eats epoch timestamps and numeric ids: an
    # international number with a leading +, or a 3-3-4 number with separators.
    (
        re.compile(
            r"(?<![\w.])\+\d{1,3}[\s.-]?\(?\d{1,4}\)?(?:[\s.-]?\d{2,4}){2,3}(?!\w)"
            r"|(?<![\w.])\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\w)"
        ),
        "[REDACTED_PHONE]",
    ),
]

# A JSON or Python-repr key that names a secret, with a quoted string value: `"api_key": "abc"`.
# Numeric values stay: `"max_tokens": 4096` is debugging data, not a secret.
_KEYED_VALUE = re.compile(
    r"""(?P<key>(?P<q>["'])[^"'\n]*?(?:"""
    + _KEY_WORDS
    + r""")[^"'\n]*?(?P=q)\s*:\s*)(?P<v>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""",
    re.IGNORECASE,
)
_KEY_NAME = re.compile(_KEY_WORDS, re.IGNORECASE)

# Attribute names that match the key deny-list but carry counts, timings or a kind, never a secret:
# `gen_ai.usage.total_tokens`, `...token_count`, `...token.type`,
# `gen_ai.performance.time_to_first_token`. A bare `token` key is still redacted.
_KEY_NAME_EXEMPT = re.compile(
    r"(?:tokens|token_count|token\.type)$|^gen_ai\.performance\.", re.IGNORECASE
)


def scrub_text(text: str) -> str:
    """`text` with every pattern replaced. Returns `text` itself when nothing matches."""
    if not text:
        return text

    def keep_quote(m: re.Match[str]) -> str:
        quote = m.group("v")[0]
        return f"{m.group('key')}{quote}{REDACTED}{quote}"

    out = _KEYED_VALUE.sub(keep_quote, text)
    for pattern, replacement in PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def _scrub_value(key: str | None, value: Any) -> Any:
    if isinstance(value, str):
        if key and _KEY_NAME.search(key) and not _KEY_NAME_EXEMPT.search(key):
            return REDACTED
        return scrub_text(value)
    if isinstance(value, (list, tuple)):
        return type(value)(scrub_text(v) if isinstance(v, str) else v for v in value)
    return value


def _scrub_attributes(attributes: Any) -> dict[str, Any]:
    return {key: _scrub_value(key, value) for key, value in attributes.items()}


def make_scrubber() -> Any:
    """A span processor that redacts string attributes, string items in list attributes, event
    attributes and the status text.

    Event attributes include the `exception` event OpenTelemetry records: an exception message can
    echo an Authorization header as easily as a prompt can. A scrub failure never drops the span.
    """
    from opentelemetry.sdk.trace import Event, SpanProcessor
    from opentelemetry.trace import Status

    class ScrubbingSpanProcessor(SpanProcessor):
        def on_end(self, span: Any) -> None:
            try:
                attributes = getattr(span, "_attributes", None)
                if attributes:
                    span._attributes = _scrub_attributes(attributes)
                events = getattr(span, "_events", None)
                if events:
                    span._events = [
                        Event(e.name, _scrub_attributes(e.attributes), e.timestamp)
                        if e.attributes
                        else e
                        for e in events
                    ]
                status = getattr(span, "_status", None)
                if status is not None and status.description:
                    span._status = Status(status.status_code, scrub_text(status.description))
            except Exception:  # noqa: BLE001
                log.warning("span scrub failed; span exported unscrubbed", exc_info=True)

    return ScrubbingSpanProcessor()


def install_scrubber() -> bool:
    """Put the scrubber immediately before the exporting processor. True when installed.

    A span reaches the processors in registration order and the Netra SDK registers its exporter
    last, so anything after it would edit a span already queued for export, and anything earlier
    than the SDK's own processors could miss the text they add (one copies prompt text into `input`
    and `output` on end). OpenTelemetry has no public API for inserting a processor, so this edits
    the provider's list. It raises nothing: when the pipeline has another shape it logs an error and
    returns False, and the caller decides.
    """
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        multi = trace.get_tracer_provider()._active_span_processor  # type: ignore[attr-defined]
        processors = multi._span_processors
        if not processors or not isinstance(
            processors[-1], (BatchSpanProcessor, SimpleSpanProcessor)
        ):
            raise RuntimeError("the last span processor is not the exporter")
        multi._span_processors = (*processors[:-1], make_scrubber(), processors[-1])
        return True
    except Exception:  # noqa: BLE001
        log.error(
            "could not install the span scrubber; spans would export unscrubbed", exc_info=True
        )
        return False
