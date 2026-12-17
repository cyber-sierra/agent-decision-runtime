"""Netra tracing for the daemon. The only module that imports the Netra SDK.

Off unless NETRA_TRACING is true AND NETRA_API_KEY AND NETRA_OTLP_ENDPOINT are set. Without an
endpoint the SDK prints every span, input and output included, to stdout, so Netra is skipped
instead. The SDK is the optional ``netra`` extra and is imported lazily: a missing package, a
failed init or a failed export never reaches a caller, and never delays a hook (the hook command
does not load this module).

NETRA_TRACE_CONTENT (default off) controls prompt and completion text: only an explicit true lets
it into a span. A span processor in front of the exporters drops content attributes while the flag
is off, because an instrumentor can write them whatever the flag says. While it is on, every
exported span string is scrubbed of secrets and contact data first (adr.core.trace_scrub): the
patterns remove tokens, keys, URL credentials, emails and phone numbers, not business text. If the
scrubber cannot be installed, content stays off.

Spans: one HTTP root span per daemon request (``POST /event``), one generation span per model
call. The Anthropic SDK is instrumented by the SDK; the OpenAI-compatible gateway uses plain
urllib, so llm_span() writes that span.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from collections.abc import Iterator
from typing import Any

from adr.core.trace_scrub import install_scrubber

log = logging.getLogger(__name__)

_TRUTHY = {"1", "true", "yes", "y", "on"}

_on = False
_content = False

# Attributes that carry prompt, completion or argument text. The three gen_ai names are the
# OpenTelemetry GenAI ones the Anthropic instrumentor writes while content is on. `conversation`
# holds the chat-preview entries written by Netra.add_conversation, which has no content flag of
# its own.
_CONTENT_ATTRIBUTES = frozenset(
    {
        "input",
        "output",
        "conversation",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.system_instructions",
        "netra.error_message",  # the SDK copies the exception text here when a span fails
        "netra.prompt",
        "netra.negative_prompt",
        "netra.user.input",
        "netra.user.output",
        "netra.entity.input",
        "netra.entity.output",
        "netra.root.input",
        "netra.root.output",
    }
)
_CONTENT_PREFIXES = ("gen_ai.prompt.", "gen_ai.completion.", "llm.prompts", "llm.completions")
# An exception event holds the message and the stack trace, which can quote provider or document
# text.
_EXCEPTION_TEXT = frozenset({"exception.message", "exception.stacktrace"})


def enabled() -> bool:
    return _on


def _env_on(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def _content_wanted() -> bool:
    """Off unless NETRA_TRACE_CONTENT is explicitly true."""
    return _env_on("NETRA_TRACE_CONTENT")


def _service_version() -> str | None:
    explicit = os.environ.get("SERVICE_VERSION") or os.environ.get("K_REVISION")
    if explicit:
        return explicit
    try:
        from importlib.metadata import version

        return version("adr")
    except Exception:  # noqa: BLE001
        return None


def init(app_name: str = "agent-decision-runtime") -> bool:
    """Start Netra when the three settings are present. Never raises."""
    global _on, _content
    api_key = os.environ.get("NETRA_API_KEY")
    endpoint = os.environ.get("NETRA_OTLP_ENDPOINT")
    if _on or not (_env_on("NETRA_TRACING") and api_key and endpoint):
        return _on
    try:
        from netra import Netra
        from netra.instrumentation.instruments import DEFAULT_INSTRUMENTS_FOR_ROOT, InstrumentSet

        content = _content_wanted()
        version = _service_version()
        # anthropic 2.x traces its own calls and writes traceparent and baggage into every request
        # to the Anthropic API. The Anthropic instrumentor already records each call, so the
        # native spans only duplicate it and the headers leave the daemon. An explicit setting
        # wins.
        os.environ.setdefault("ANTHROPIC_OPEN_TELEMETRY", "false")
        # Read when the Starlette instrumentation is imported; the daemon's probe is not worth a
        # span.
        os.environ.setdefault("OTEL_PYTHON_STARLETTE_EXCLUDED_URLS", "health")
        Netra.init(
            app_name=app_name,
            environment=os.environ.get("ENVIRONMENT", "development"),
            headers=f"x-api-key={api_key}",
            trace_content=content,
            resource_attributes={"service.version": version} if version else None,
            # Only what is listed runs. No HTTP-client instrumentor: it would put traceparent and
            # baggage on the calls to the model endpoint, a third party. The OpenAI-compatible
            # calls get llm_span().
            instruments={InstrumentSet.ANTHROPIC, InstrumentSet.THREADING},
            block_instruments={InstrumentSet.HTTPX, InstrumentSet.REQUESTS, InstrumentSet.AIOHTTP},
            # The SDK drops a root span from an instrumentation outside this set and re-parents its
            # children, so a Starlette server span needs to be listed (FastAPI is in the default).
            root_instruments={*DEFAULT_INSTRUMENTS_FOR_ROOT, InstrumentSet.STARLETTE},
        )
        if content and not install_scrubber():
            # Fail closed: without the scrubber the opt-in cannot be honoured, so the guard strips
            # content as it does by default.
            log.error("netra trace content stays off: the span scrubber could not be installed")
            content = False
        _install_export_guard(strip_content=not content)
        _content, _on = content, True
        log.info("netra tracing on (content=%s)", content)
    except Exception:  # noqa: BLE001 - observability must not break the daemon
        log.exception("netra init failed; continuing without tracing")
        _on = False
        try:  # the SDK may already be exporting without the guard
            from netra import Netra

            Netra.shutdown()
        except Exception:  # noqa: BLE001
            log.debug("netra shutdown after a failed init also failed", exc_info=True)
    return _on


def make_export_guard(strip_content: bool) -> Any:
    """A span processor that runs in front of the exporters.

    Sets ERROR on a span that holds an exception event but still has status UNSET (netra-sdk's task
    and the instrumentors do not always set it, and Netra's error flag follows the event or the
    status). While content is off it also drops prompt and completion text, and the message and
    stack trace of exception events (the status description repeats the message too).

    Built on demand: the OpenTelemetry SDK is an optional extra, and importing this module must not
    need it.
    """
    from opentelemetry.sdk.trace import Event, SpanProcessor
    from opentelemetry.trace import Status, StatusCode

    def without_exception_text(event: Any) -> Any:
        if event.name != "exception":
            return event
        kept = {k: v for k, v in (event.attributes or {}).items() if k not in _EXCEPTION_TEXT}
        return Event(event.name, kept, event.timestamp)

    class ExportGuard(SpanProcessor):
        def on_end(self, span: Any) -> None:
            try:
                has_exception = any(e.name == "exception" for e in span.events)
                if has_exception and span.status.status_code != StatusCode.ERROR:
                    description = None if strip_content else span.status.description
                    span._status = Status(StatusCode.ERROR, description)
                if not strip_content:
                    return
                attrs = getattr(span, "_attributes", None)
                if attrs:
                    span._attributes = {  # a plain dict: later processors only read and set keys
                        k: v
                        for k, v in attrs.items()
                        if k not in _CONTENT_ATTRIBUTES and not k.startswith(_CONTENT_PREFIXES)
                    }
                if has_exception:
                    span._events = [without_exception_text(e) for e in span.events]
                    if span.status.description:
                        span._status = Status(span.status.status_code)
            except Exception:  # noqa: BLE001
                log.debug("netra export guard failed on a span", exc_info=True)

    return ExportGuard()


def _install_export_guard(*, strip_content: bool) -> None:
    """Put the guard first: a processor added later runs after the span is queued for export."""
    from opentelemetry import trace

    multi = trace.get_tracer_provider()._active_span_processor  # type: ignore[attr-defined]
    multi._span_processors = (make_export_guard(strip_content), *multi._span_processors)


def instrument_app(app: Any) -> None:
    """Open an HTTP root span per request, named `METHOD /route`. Call on the built app."""
    if not _on:
        return
    try:
        from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
        from opentelemetry.instrumentation.starlette import StarletteInstrumentor

        StarletteInstrumentor.instrument_app(app)
        # One span per ASGI receive and send is noise. The Starlette instrumentation has no option
        # for it, so the option of the ASGI middleware it added is set and the stack rebuilt.
        for middleware in app.user_middleware:
            if middleware.cls is OpenTelemetryMiddleware:
                middleware.kwargs["exclude_spans"] = ["receive", "send"]
        app.middleware_stack = app.build_middleware_stack()
    except Exception:  # noqa: BLE001
        log.warning("netra Starlette instrumentation failed", exc_info=True)


def stamp_request(
    task: str, *, request_id: str | None, run_id: str | None = None, **attrs: str
) -> None:
    """Session, `task` and extra attributes on the current (root) span and the spans below it.

    Session = the inbound x-request-id, else the run id (the hooks send no request id; a run is the
    unit a reader wants to see together). The daemon has no user or tenant: one local user per
    project daemon.
    """
    if not _on:
        return
    try:
        from netra import Netra
        from opentelemetry import baggage, trace
        from opentelemetry import context as otel_context

        session = request_id or run_id
        if session:
            Netra.set_session_id(session)
        # Netra's set_custom_attributes tags the current span only; the baggage keys below are the
        # ones the SDK copies onto every span it starts, so the tag also reaches the model-call
        # spans.
        ctx = baggage.set_baggage("custom_keys", "task")
        ctx = baggage.set_baggage("custom.task", task, ctx)
        otel_context.attach(ctx)
        span = trace.get_current_span()
        if span.is_recording():
            span.set_attribute("netra.custom.task", task)
            for key, value in attrs.items():
                span.set_attribute(key, value)
    except Exception:  # noqa: BLE001
        log.debug("netra request stamp failed", exc_info=True)


def _chat_content(value: Any) -> Any:
    """What Netra.add_conversation takes: a string or a dict. Other values go as JSON text."""
    return value if isinstance(value, (str, dict)) else json.dumps(value, default=str)


def _add_conversation(kind: str, value: Any) -> None:
    """Record `value` as a chat-preview entry on the current span, only while content is on.

    The trace view draws its User and Assistant boxes from `conversation` entries; the prompt and
    completion attributes only fill the Metadata list. The trace's root span shows the entries of
    all its spans, so the generation span writes them and the root writes none. Never raises.
    """
    if not (_on and _content) or not value:
        return
    try:
        from netra import Netra
        from netra.session_manager import ConversationType

        role = "user" if kind == "input" else "assistant"
        Netra.add_conversation(ConversationType(kind), role, _chat_content(value))
    except Exception:  # noqa: BLE001
        log.debug("netra conversation entry not set", exc_info=True)


class LlmRecorder:
    """Writes usage and the answer onto one generation span; does nothing when there is none."""

    def __init__(self, span: Any = None) -> None:
        self._span = span

    def usage(self, input_tokens: int | None, output_tokens: int | None) -> None:
        if self._span is None:
            return
        try:
            if input_tokens is not None:
                self._span.set_attribute("gen_ai.usage.prompt_tokens", int(input_tokens))
            if output_tokens is not None:
                self._span.set_attribute("gen_ai.usage.completion_tokens", int(output_tokens))
        except Exception:  # noqa: BLE001
            log.debug("netra usage not set", exc_info=True)

    def output(self, data: Any) -> None:
        if self._span is None or not _content:
            return
        try:
            self._span.set_attribute("gen_ai.completion.0.role", "assistant")
            self._span.set_attribute("gen_ai.completion.0.content", json.dumps(data, default=str))
        except Exception:  # noqa: BLE001
            log.debug("netra output not set", exc_info=True)
        _add_conversation("output", data)


@contextlib.contextmanager
def llm_span(
    name: str, *, model: str, system: str, prompt: str | None = None
) -> Iterator[LlmRecorder]:
    """One GENERATION span around a model call made over plain HTTP. No-op while Netra is off.

    The model name and token counts always go on; the prompt only while content is on. An exception
    from the body is recorded on the span (event and ERROR status) and re-raised.
    """
    if not _on:
        yield LlmRecorder()
        return
    try:
        from netra import Netra, SpanType

        cm = Netra.start_span(name, as_type=SpanType.GENERATION)
        span = cm.__enter__()
    except Exception:  # noqa: BLE001
        log.debug("netra generation span not started", exc_info=True)
        yield LlmRecorder()
        return
    try:
        span.set_attribute("gen_ai.system", system)
        span.set_attribute("gen_ai.request.model", model)
        span.set_model(model)
        if prompt is not None and _content:
            span.set_prompt(prompt)
    except Exception:  # noqa: BLE001
        log.debug("netra generation attributes not set", exc_info=True)
    if prompt is not None:
        _add_conversation("input", prompt)
    try:
        yield LlmRecorder(span)
    except BaseException as exc:
        cm.__exit__(type(exc), exc, exc.__traceback__)  # records the exception and sets ERROR
        raise
    else:
        cm.__exit__(None, None, None)
