"""Netra tracing: off by default, and the export guard that keeps prompt and exception text out."""

from __future__ import annotations

import pytest

from adr.core import tracing

pytest.importorskip("opentelemetry.sdk.trace")

from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter,
)
from opentelemetry.trace import StatusCode  # noqa: E402


def _finished_span(*, strip_content: bool):  # type: ignore[no-untyped-def]
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    # In front of the exporter, as in production.
    provider.add_span_processor(tracing.make_export_guard(strip_content))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    span = provider.get_tracer("t").start_span("llm")
    span.set_attribute("gen_ai.prompt.0.content", "secret prompt")
    span.set_attribute("gen_ai.input.messages", "secret prompt")
    span.set_attribute("netra.error_message", "secret detail")
    span.set_attribute("gen_ai.request.model", "m")
    span.record_exception(RuntimeError("secret detail"))  # the status stays UNSET
    span.end()
    return exporter.get_finished_spans()[0]


def test_guard_sets_error_and_strips_text_while_content_is_off() -> None:
    span = _finished_span(strip_content=True)
    assert span.status.status_code == StatusCode.ERROR
    assert dict(span.attributes or {}) == {"gen_ai.request.model": "m"}
    (event,) = span.events
    attrs = dict(event.attributes or {})
    assert attrs["exception.type"] == "RuntimeError"
    assert "exception.message" not in attrs and "exception.stacktrace" not in attrs
    assert span.status.description is None


def test_guard_keeps_text_while_content_is_on() -> None:
    span = _finished_span(strip_content=False)
    assert span.status.status_code == StatusCode.ERROR
    assert (span.attributes or {})["gen_ai.prompt.0.content"] == "secret prompt"
    assert (span.events[0].attributes or {})["exception.message"] == "secret detail"


@pytest.mark.parametrize(
    "env",
    [
        {},
        {
            "NETRA_TRACING": "false",
            "NETRA_API_KEY": "k",
            "NETRA_OTLP_ENDPOINT": "http://127.0.0.1:1",
        },
        # No endpoint: the SDK would print every span to stdout.
        {"NETRA_TRACING": "true", "NETRA_API_KEY": "k"},
        {"NETRA_TRACING": "true", "NETRA_OTLP_ENDPOINT": "http://127.0.0.1:1"},
    ],
)
def test_init_is_off_unless_all_three_settings_are_present(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    for name in ("NETRA_TRACING", "NETRA_API_KEY", "NETRA_OTLP_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(tracing, "_on", False)
    assert tracing.init() is False
    assert tracing.enabled() is False


def test_helpers_are_no_ops_while_off() -> None:
    assert tracing.enabled() is False
    tracing.stamp_request("event", request_id="r")
    with tracing.llm_span("x", model="m", system="s", prompt="p") as rec:
        rec.usage(1, 2)
        rec.output({"a": 1})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ("", False),
        ("false", False),
        ("0", False),
        ("garbage", False),
        ("true", True),
        (" TRUE ", True),
        ("1", True),
    ],
)
def test_content_is_off_unless_explicitly_true(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
) -> None:
    monkeypatch.delenv("NETRA_TRACE_CONTENT", raising=False)
    if value is not None:
        monkeypatch.setenv("NETRA_TRACE_CONTENT", value)
    assert tracing._content_wanted() is expected
    assert tracing._content is False  # the module default is off before init
