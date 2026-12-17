"""The span scrubber: a case per pattern, benign text, the processor, its position, fail closed."""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest

from adr.core import trace_scrub, tracing
from adr.core.trace_scrub import install_scrubber, scrub_text

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlLXZhbHVl"

# (what the pattern covers, text holding a secret, the secret that must be gone)
SECRET_CASES = [
    ("jwt", f"token was {JWT} in the header", JWT),
    ("bearer", "Authorization: Bearer abcDEF1234567890xyz", "abcDEF1234567890xyz"),
    ("bearer lower case", "sent bearer abcDEF1234567890xyz upstream", "abcDEF1234567890xyz"),
    ("openai key", "key sk-proj-abcdefghijklmnop1234 leaked", "sk-proj-abcdefghijklmnop1234"),
    ("slack key", "xoxb-1234567890-abcdefghij", "xoxb-1234567890-abcdefghij"),
    ("aws key", "AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
    (
        "github key",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    ),
    (
        "google key",
        "AIzaSyA-abcdefghijklmnopqrstuvwxyz012345",
        "AIzaSyA-abcdefghijklmnopqrstuvwxyz012345",
    ),
    ("url credentials", "postgres://admin:hunter2pass@db.internal:5432/app", "hunter2pass"),
    (
        "presigned url",
        "GET https://bucket.s3.amazonaws.com/f.xlsx?X-Amz-Signature=abc123def456&X-Amz-Expires=300",
        "abc123def456",
    ),
    ("email", "write to jane.doe+grc@example.co.uk today", "jane.doe+grc@example.co.uk"),
    ("phone international", "call +1 415 555 2671 now", "415 555 2671"),
    ("phone separators", "call (415) 555-2671 now", "555-2671"),
    ("json key", '{"user": "a", "api_key": "plain-looking-value"}', "plain-looking-value"),
    ("repr key", "{'password': 'hunter2'}", "hunter2"),
]


@pytest.mark.parametrize(("kind", "text", "secret"), SECRET_CASES, ids=[c[0] for c in SECRET_CASES])
def test_secret_is_redacted(kind: str, text: str, secret: str) -> None:
    out = scrub_text(text)
    assert secret not in out
    assert out != text


def test_benign_text_is_unchanged() -> None:
    text = (
        "Policy v2 was approved on 2026-12-16 by the board; request "
        "123e4567-e89b-12d3-a456-426614174000 used 4096 max_tokens at 1781234567890 ms, "
        "control AC-2(1) passed."
    )
    assert scrub_text(text) == text
    assert scrub_text('{"max_tokens": 4096}') == '{"max_tokens": 4096}'
    assert scrub_text("") == ""


def test_the_cases_fail_when_a_pattern_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guards the guard: with the bearer pattern gone, its case stops passing."""
    kept = [p for p in trace_scrub.PATTERNS if "bearer" not in p[0].pattern]
    monkeypatch.setattr(trace_scrub, "PATTERNS", kept)
    with pytest.raises(AssertionError):
        test_secret_is_redacted(
            "bearer", "Authorization: Bearer abcDEF1234567890xyz", "abcDEF1234567890xyz"
        )


def _export(build: Any) -> Any:
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(trace_scrub.make_scrubber())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("t").start_as_current_span("work") as span:
        build(span)
    return exporter.get_finished_spans()[0]


def test_attributes_lists_events_and_status_are_scrubbed() -> None:
    from opentelemetry.trace import Status, StatusCode

    def build(span: Any) -> None:
        span.set_attribute("input", "Bearer abcDEF1234567890xyz")
        span.set_attribute("tags", ["fine", "mail jane@example.com"])
        span.set_attribute("gen_ai.usage.total_tokens", 120)
        span.set_attribute("gen_ai.performance.time_to_first_token", "0.42")
        span.set_attribute("http.request.header.authorization", "Basic dXNlcjpwYXNz")
        span.add_event("note", {"detail": "call +1 415 555 2671"})
        span.set_status(Status(StatusCode.ERROR, f"failed with {JWT}"))

    done = _export(build)
    assert done.attributes["input"] == "Bearer [REDACTED]"
    assert list(done.attributes["tags"]) == ["fine", "mail [REDACTED_EMAIL]"]
    assert done.attributes["gen_ai.usage.total_tokens"] == 120
    assert done.attributes["gen_ai.performance.time_to_first_token"] == "0.42"
    assert done.attributes["http.request.header.authorization"] == "[REDACTED]"
    assert done.events[0].attributes["detail"] == "call [REDACTED_PHONE]"
    assert JWT not in done.status.description


def test_exception_event_message_is_scrubbed() -> None:
    def build(span: Any) -> None:
        try:
            raise RuntimeError("401 from upstream, Authorization: Bearer abcDEF1234567890xyz")
        except RuntimeError as exc:
            span.record_exception(exc)

    done = _export(build)
    event = next(e for e in done.events if e.name == "exception")
    assert "abcDEF1234567890xyz" not in event.attributes["exception.message"]
    assert "abcDEF1234567890xyz" not in event.attributes["exception.stacktrace"]


def test_conversation_entries_are_scrubbed() -> None:
    """Chat-preview entries are a JSON string in `conversation`; the patterns run over that text."""
    entries = (
        '[{"type": "input", "role": "user", '
        '"content": "Contact jane@example.com, Bearer abcDEF1234567890xyz"}]'
    )

    done = _export(lambda span: span.set_attribute("conversation", entries))
    exported = done.attributes["conversation"]
    assert "jane@example.com" not in exported
    assert "abcDEF1234567890xyz" not in exported
    assert '"role": "user"' in exported


def test_llm_span_conversation_entries_are_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    """llm_span writes `conversation` entries as Netra does; the scrubber cleans them."""
    pytest.importorskip("opentelemetry.sdk.trace")
    pytest.importorskip("netra")
    from netra import Netra
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(trace_scrub.make_scrubber())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("t")

    class Cm:
        def __enter__(self) -> Any:
            self._cm = tracer.start_as_current_span("llm")
            span = self._cm.__enter__()
            span.set_model = lambda model: None
            span.set_prompt = lambda prompt: None
            return span

        def __exit__(self, *exc: Any) -> Any:
            return self._cm.__exit__(*exc)

    monkeypatch.setattr(Netra, "start_span", staticmethod(lambda name, as_type=None: Cm()))
    monkeypatch.setattr(
        Netra,
        "add_conversation",
        staticmethod(lambda kind, role, content: _record_conversation(kind, role, content)),
    )
    monkeypatch.setattr(tracing, "_on", True)
    monkeypatch.setattr(tracing, "_content", True)
    with tracing.llm_span(
        "x", model="m", system="openai", prompt="mail jane@example.com Bearer abcDEF1234567890xyz"
    ) as rec:
        rec.output({"answer": "call +1 415 555 2671"})

    (span,) = exporter.get_finished_spans()
    exported = str(span.attributes["conversation"])
    for secret in ("jane@example.com", "abcDEF1234567890xyz", "415 555 2671"):
        assert secret not in exported
    assert "[REDACTED_EMAIL]" in exported


def _record_conversation(kind: Any, role: str, content: Any) -> None:
    """Append an entry to the `conversation` JSON string, as Netra.add_conversation does."""
    import json

    from opentelemetry import trace

    span = trace.get_current_span()
    text = content if isinstance(content, str) else json.dumps(content)
    entries = json.loads(str((span.attributes or {}).get("conversation", "[]")))
    entries.append({"type": kind.value, "role": role, "content": text})
    span.set_attribute("conversation", json.dumps(entries))


def test_install_puts_the_scrubber_immediately_before_the_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    provider = TracerProvider()
    first = SimpleSpanProcessor(InMemorySpanExporter())
    exporter = SimpleSpanProcessor(InMemorySpanExporter())
    provider.add_span_processor(first)
    provider.add_span_processor(exporter)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    assert install_scrubber() is True
    processors = provider._active_span_processor._span_processors
    assert processors[0] is first
    assert type(processors[1]).__name__ == "ScrubbingSpanProcessor"
    assert processors[2] is exporter


def test_install_reports_a_pipeline_it_does_not_recognise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry import trace

    provider = SimpleNamespace(
        _active_span_processor=SimpleNamespace(_span_processors=("not an exporter",))
    )
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    assert install_scrubber() is False


def _fake_netra_for_init(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A stand-in `netra` package whose init records the content flag it was given."""
    seen: dict[str, Any] = {}

    class Netra:
        @staticmethod
        def init(**kwargs: Any) -> None:
            seen["trace_content"] = kwargs["trace_content"]

        @staticmethod
        def shutdown() -> None:
            pass

    instruments = types.ModuleType("netra.instrumentation.instruments")
    names = SimpleNamespace(ANTHROPIC=1, THREADING=2, HTTPX=3, REQUESTS=4, AIOHTTP=5, STARLETTE=6)
    instruments.InstrumentSet = names  # type: ignore[attr-defined]
    instruments.DEFAULT_INSTRUMENTS_FOR_ROOT = set()  # type: ignore[attr-defined]
    netra = types.ModuleType("netra")
    netra.Netra = Netra  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "netra", netra)
    monkeypatch.setitem(sys.modules, "netra.instrumentation", types.ModuleType("x"))
    monkeypatch.setitem(sys.modules, "netra.instrumentation.instruments", instruments)
    return seen


def _init_env(monkeypatch: pytest.MonkeyPatch, content: str | None) -> list[bool]:
    """Set the env, stub the guard, return the strip_content values the guard is installed with."""
    monkeypatch.setenv("NETRA_TRACING", "true")
    monkeypatch.setenv("NETRA_API_KEY", "k")
    monkeypatch.setenv("NETRA_OTLP_ENDPOINT", "http://127.0.0.1:1")
    if content is None:
        monkeypatch.delenv("NETRA_TRACE_CONTENT", raising=False)
    else:
        monkeypatch.setenv("NETRA_TRACE_CONTENT", content)
    monkeypatch.setattr(tracing, "_on", False)
    monkeypatch.setattr(tracing, "_content", False)
    guards: list[bool] = []
    monkeypatch.setattr(
        tracing, "_install_export_guard", lambda *, strip_content: guards.append(strip_content)
    )
    return guards


def test_init_installs_the_scrubber_when_content_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_netra_for_init(monkeypatch)
    guards = _init_env(monkeypatch, "true")
    installed: list[bool] = []
    monkeypatch.setattr(tracing, "install_scrubber", lambda: installed.append(True) or True)
    assert tracing.init() is True
    assert installed == [True]
    assert guards == [False]
    assert tracing._content is True


def test_init_keeps_content_off_when_the_scrubber_cannot_install(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fake_netra_for_init(monkeypatch)
    guards = _init_env(monkeypatch, "true")
    monkeypatch.setattr(tracing, "install_scrubber", lambda: False)
    with caplog.at_level("ERROR", logger="adr.core.tracing"):
        assert tracing.init() is True
    assert guards == [True]  # the guard strips content
    assert tracing._content is False  # llm_span writes no prompt or answer
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_init_does_not_install_the_scrubber_while_content_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _fake_netra_for_init(monkeypatch)
    guards = _init_env(monkeypatch, None)
    installed: list[bool] = []
    monkeypatch.setattr(tracing, "install_scrubber", lambda: installed.append(True) or True)
    assert tracing.init() is True
    assert installed == []
    assert guards == [True]
    assert seen["trace_content"] is False
    assert tracing._content is False
