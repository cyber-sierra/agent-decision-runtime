"""Netra tracing: off by default, and the export guard that keeps prompt and exception text out."""

from __future__ import annotations

import contextlib
import enum
import sys
import types
from typing import Any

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


def test_guard_drops_chat_preview_entries_only_while_content_is_off() -> None:
    entries = '[{"type": "input", "role": "user", "content": "secret prompt"}]'

    def exported(strip_content: bool) -> dict[str, Any]:
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(tracing.make_export_guard(strip_content))
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        span = provider.get_tracer("t").start_span("llm")
        span.set_attribute("conversation", entries)
        span.set_attribute("gen_ai.request.model", "m")
        span.end()
        return dict(exporter.get_finished_spans()[0].attributes or {})

    assert exported(strip_content=True) == {"gen_ai.request.model": "m"}
    assert exported(strip_content=False)["conversation"] == entries


class _FakeSpan:
    def set_attribute(self, key: str, value: object) -> None:
        pass

    def set_model(self, model: str) -> None:
        pass

    def set_prompt(self, prompt: str) -> None:
        pass


def _fake_netra(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, object]]:
    """A stand-in `netra` package that records add_conversation calls."""
    calls: list[tuple[str, str, object]] = []

    class ConversationType(enum.Enum):
        INPUT = "input"
        OUTPUT = "output"

    class Netra:
        @staticmethod
        @contextlib.contextmanager
        def start_span(name: str, as_type: object = None) -> Any:
            yield _FakeSpan()

        @staticmethod
        def add_conversation(kind: ConversationType, role: str, content: object) -> None:
            calls.append((kind.value, role, content))

    netra = types.ModuleType("netra")
    netra.Netra = Netra  # type: ignore[attr-defined]
    netra.SpanType = types.SimpleNamespace(GENERATION="generation")  # type: ignore[attr-defined]
    session = types.ModuleType("netra.session_manager")
    session.ConversationType = ConversationType  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "netra", netra)
    monkeypatch.setitem(sys.modules, "netra.session_manager", session)
    monkeypatch.setattr(tracing, "_on", True)
    return calls


def test_llm_span_records_prompt_and_answer_as_chat_preview_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The trace view draws its User / Assistant boxes from `conversation` entries, not from the
    prompt and completion attributes."""
    calls = _fake_netra(monkeypatch)
    monkeypatch.setattr(tracing, "_content", True)
    with tracing.llm_span("x", model="m", system="openai", prompt="Is it encrypted?") as rec:
        rec.output({"verdict": "yes"})
    assert calls == [
        ("input", "user", "Is it encrypted?"),
        ("output", "assistant", {"verdict": "yes"}),
    ]


def test_llm_span_records_no_chat_preview_entries_while_content_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _fake_netra(monkeypatch)
    monkeypatch.setattr(tracing, "_content", False)
    with tracing.llm_span("x", model="m", system="openai", prompt="secret") as rec:
        rec.output({"verdict": "secret"})
    assert calls == []


def test_chat_content_is_a_string_or_a_dict() -> None:
    assert tracing._chat_content("text") == "text"
    assert tracing._chat_content({"a": 1}) == {"a": 1}
    assert tracing._chat_content(["x", 2]) == '["x", 2]'
