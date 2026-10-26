from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from adr.verify.gateway import AnthropicModel, FakeModel, ModelError, cost_usd, model_from_env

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


def test_model_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADR_DECOMPOSER_MODEL", raising=False)
    assert model_from_env("decomposer") is None
    monkeypatch.setenv("ADR_DECOMPOSER_MODEL", "anthropic:claude-sonnet-5-5")
    monkeypatch.setenv("ADR_DECOMPOSER_EFFORT", "medium")
    model = model_from_env("decomposer")
    assert isinstance(model, AnthropicModel)
    assert (model.model, model.effort, model.name) == (
        "claude-sonnet-5-5",
        "medium",
        "anthropic:claude-sonnet-5-5",
    )
    monkeypatch.setenv("ADR_DECOMPOSER_MODEL", "openai:gpt")
    with pytest.raises(ValueError, match="unsupported"):
        model_from_env("decomposer")
