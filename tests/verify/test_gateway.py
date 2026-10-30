from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from adr.verify.gateway import (
    AnthropicModel,
    CachedModel,
    FakeModel,
    ModelError,
    OpenAICompatibleModel,
    cost_usd,
    model_family,
    model_from_spec,
)

SCHEMA = {"type": "object", "additionalProperties": False, "properties": {}, "required": []}


class StubClient:
    """Stands in for anthropic.Anthropic: records the request, returns a canned reply."""

    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.kwargs: dict[str, Any] = {}
        self.timeout: float | None = None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def with_options(self, timeout: float) -> StubClient:
        self.timeout = timeout
        return self

    def _create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _reply(text: str | None, stop: str = "end_turn", model: str = "claude-opus-5-5") -> Any:
    content = [SimpleNamespace(type="thinking", thinking="")]
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(
        content=content,
        stop_reason=stop,
        model=model,
        stop_details=None,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
    )


def _generate(model: AnthropicModel) -> Any:
    return model.generate(system="s", prompt="p", schema=SCHEMA, max_tokens=100, timeout_s=3)


def test_request_shape_and_result() -> None:
    client = StubClient(_reply(json.dumps({"claims": []})))
    result = _generate(AnthropicModel(client=client))
    assert result.data == {"claims": []}
    assert result.cost_usd == pytest.approx((1000 * 4 + 500 * 20) / 1e6)
    k = client.kwargs
    assert k["model"] == "claude-opus-5-5" and k["system"] == "s"
    assert k["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }
    assert k["betas"] == ["server-side-fallback-2026-07-01"] and k["fallbacks"] == "default"
    assert "tool_choice" not in k and "thinking" not in k
    assert client.timeout == 3


def test_numeric_bounds_are_not_sent_to_claude() -> None:
    from adr.verify.judge import SCHEMA as JUDGE_SCHEMA

    client = StubClient(_reply("{}"))
    AnthropicModel(client=client).generate(
        system="s", prompt="p", schema=JUDGE_SCHEMA, max_tokens=100, timeout_s=3
    )
    sent = client.kwargs["output_config"]["format"]["schema"]
    assert sent["properties"]["probability"] == {"type": "number"}
    assert JUDGE_SCHEMA["properties"]["probability"]["maximum"] == 1  # not mutated


def test_fallback_model_is_recorded_and_priced() -> None:
    client = StubClient(_reply("{}", model="claude-sonnet-5-5"))
    result = _generate(AnthropicModel(client=client))
    assert result.model == "claude-sonnet-5-5"
    assert result.cost_usd == pytest.approx((1000 * 2 + 500 * 10) / 1e6)


def test_fallbacks_can_be_turned_off() -> None:
    client = StubClient(_reply("{}"))
    _generate(AnthropicModel(client=client, fallbacks=False))
    assert "fallbacks" not in client.kwargs and "betas" not in client.kwargs


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (_reply("{}", stop="refusal"), "refused"),
        (_reply('{"a"', stop="max_tokens"), "truncated"),
        (_reply(None), "no text block"),
        (_reply("not json"), "invalid JSON"),
        (_reply("[1, 2]"), "not a JSON object"),
        (TimeoutError("slow"), "TimeoutError"),
    ],
)
def test_failures_raise_model_error(reply: Any, message: str) -> None:
    with pytest.raises(ModelError, match=message):
        _generate(AnthropicModel(client=StubClient(reply)))


def test_cost_unknown_model() -> None:
    assert cost_usd("some-other-model", 10, 10) is None


def test_fake_model() -> None:
    fake = FakeModel({"a": 1}, ModelError("down"), lambda s, p, schema: {"echo": p})
    assert fake.generate(system="s", prompt="p", schema={}, max_tokens=1, timeout_s=1).data == {
        "a": 1
    }
    with pytest.raises(ModelError):
        fake.generate(system="s", prompt="p", schema={}, max_tokens=1, timeout_s=1)
    assert fake.generate(system="s", prompt="q", schema={}, max_tokens=1, timeout_s=1).data == {
        "echo": "q"
    }
    with pytest.raises(ModelError, match="no scripted response"):
        fake.generate(system="s", prompt="p", schema={}, max_tokens=1, timeout_s=1)
    assert len(fake.calls) == 4


def test_model_from_spec() -> None:
    model = model_from_spec("anthropic:claude-sonnet-5-5", "medium")
    assert isinstance(model, AnthropicModel)
    assert (model.model, model.effort, model.name) == (
        "claude-sonnet-5-5",
        "medium",
        "anthropic:claude-sonnet-5-5",
    )
    other = model_from_spec("openai:gpt-6", base_url="http://local/v1", api_key_env="K")
    assert isinstance(other, OpenAICompatibleModel)
    assert (other.base_url, other.api_key_env, other.name) == (
        "http://local/v1",
        "K",
        "openai:gpt-6",
    )
    with pytest.raises(ValueError, match="unsupported"):
        model_from_spec("gemini:x")


class _Stub(http.server.BaseHTTPRequestHandler):
    reply: dict[str, Any] = {}
    seen: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append({"path": self.path, "auth": self.headers["Authorization"], **body})
        out = json.dumps(type(self).reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def stub_server() -> Iterator[str]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Stub.seen = []
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


def test_openai_compatible_model(stub_server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_KEY", "sk-test")
    _Stub.reply = {
        "model": "gpt-6",
        "choices": [{"finish_reason": "stop", "message": {"content": '{"choice": "supported"}'}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    }
    model = OpenAICompatibleModel("gpt-6", base_url=stub_server, api_key_env="TEST_KEY")
    result = model.generate(
        system="s", prompt="p", schema={"type": "object"}, max_tokens=50, timeout_s=5
    )
    assert result.data == {"choice": "supported"}
    assert (result.input_tokens, result.output_tokens, result.cost_usd) == (10, 3, None)
    sent = _Stub.seen[0]
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] == "Bearer sk-test"
    assert sent["max_completion_tokens"] == 50 and "max_tokens" not in sent
    assert sent["response_format"]["json_schema"]["schema"] == {"type": "object"}
    _Stub.reply = {"choices": [{"message": {"refusal": "no"}}]}
    with pytest.raises(ModelError, match="refused"):
        model.generate(system="s", prompt="p", schema={}, max_tokens=50, timeout_s=5)
    monkeypatch.delenv("TEST_KEY")
    with pytest.raises(ModelError, match="TEST_KEY is not set"):
        model.generate(system="s", prompt="p", schema={}, max_tokens=50, timeout_s=5)


def test_cached_model_pays_once(tmp_path: Path) -> None:
    inner = FakeModel({"a": 1})
    cached = CachedModel(inner, tmp_path, role="judge")
    first = cached.generate(system="s", prompt="p", schema={}, max_tokens=10, timeout_s=1)
    again = cached.generate(system="s", prompt="p", schema={}, max_tokens=10, timeout_s=1)
    assert first.data == again.data == {"a": 1}
    assert not first.cached and again.cached and again.cost_usd == 0.0
    assert len(inner.calls) == 1  # the fake had one answer; the second came from disk
    with pytest.raises(ModelError):  # a different prompt is a different key
        cached.generate(system="s", prompt="other", schema={}, max_tokens=10, timeout_s=1)


def test_model_family() -> None:
    assert model_family("anthropic:claude-opus-5-5") == model_family("claude-opus-5") == "claude"
    assert model_family("openai:gpt-6-luna") == "gpt"


def test_an_anthropic_model_can_read_its_key_from_a_named_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("anthropic")
    model = model_from_spec("anthropic:claude-sonnet-5-5", api_key_env="ADR_ANTHROPIC_API_KEY")
    assert isinstance(model, AnthropicModel) and model.api_key_env == "ADR_ANTHROPIC_API_KEY"
    monkeypatch.delenv("ADR_ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ModelError, match="ADR_ANTHROPIC_API_KEY is not set"):
        model.generate(system="s", prompt="p", schema={}, max_tokens=10, timeout_s=1)
    # Set, it is the key the client uses, whatever ANTHROPIC_API_KEY holds.
    monkeypatch.setenv("ADR_ANTHROPIC_API_KEY", "sk-adr")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-agent")
    assert model._get_client().api_key == "sk-adr"
