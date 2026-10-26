"""The model gateway: one interface for every role that needs a model's structured
output (the decomposer now; the judge and critic later), with a provider behind it.

Callers pass a JSON schema and get back a dict that matches it, or a ModelError.
They never see free text, so tool output or a request can't steer them through
prose (design: "Evidence as data").
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

# $ per million tokens (input, output), first-party API rates. A model missing
# here is recorded with an unknown cost rather than a guessed one.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-fable-5-1": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


class ModelError(Exception):
    """The model call failed or its output can't be used: transport error,
    timeout, refusal, truncation or invalid JSON. Callers fall back."""


@dataclass(frozen=True)
class ModelResult:
    data: dict[str, Any]
    model: str  # the model that actually served the request
    latency_ms: int
    input_tokens: int
    output_tokens: int
    cost_usd: float | None


class StructuredModel(Protocol):
    name: str  # provider:model, for the record

    def generate(
        self, *, system: str, prompt: str, schema: dict[str, Any], max_tokens: int, timeout_s: float
    ) -> ModelResult: ...


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    price = PRICES_PER_MTOK.get(model)
    if price is None:
        return None
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


class AnthropicModel:
    """Claude through the official SDK (the optional ``anthropic`` extra), with
    structured outputs (``output_config.format``) for schema-valid JSON.

    Credentials resolve the SDK's usual way (ANTHROPIC_API_KEY, an auth token or
    an ``ant auth login`` profile); ADR never stores a key. Server-side refusal
    fallbacks are on by default, so a policy decline is retried on a fallback
    model inside the same call.
    """

    def __init__(
        self,
        model: str = "claude-opus-5-5",
        effort: str = "low",
        fallbacks: bool = True,
        client: Any = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.fallbacks = fallbacks
        self.name = f"anthropic:{model}"
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise ModelError(
                    "the anthropic extra is not installed: pip install 'adr[anthropic]'"
                ) from exc
            self._client = anthropic.Anthropic(max_retries=1)
        return self._client

    def generate(
        self, *, system: str, prompt: str, schema: dict[str, Any], max_tokens: int, timeout_s: float
    ) -> ModelResult:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
        }
        if self.fallbacks:
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        start = time.monotonic()
        try:
            response = client.with_options(timeout=timeout_s).beta.messages.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - any SDK or transport failure falls back
            raise ModelError(f"{type(exc).__name__}: {exc}") from exc
        latency_ms = int((time.monotonic() - start) * 1000)
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise ModelError(f"refused ({getattr(details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise ModelError("output truncated at max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ModelError("no text block in the response")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelError(f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ModelError("output is not a JSON object")
        usage = response.usage
        served = str(getattr(response, "model", self.model))
        return ModelResult(
            data=data,
            model=served,
            latency_ms=latency_ms,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost_usd(served, usage.input_tokens, usage.output_tokens),
        )


class FakeModel:
    """A scripted model for tests and offline replay. Each call takes the next
    response: a dict to return, an exception to raise, or a callable that gets
    (system, prompt, schema) and returns either."""

    name = "fake:scripted"

    def __init__(self, *responses: dict[str, Any] | Exception | Callable[..., Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate(
        self, *, system: str, prompt: str, schema: dict[str, Any], max_tokens: int, timeout_s: float
    ) -> ModelResult:
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if not self._responses:
            raise ModelError("fake model has no scripted response left")
        response = self._responses.pop(0)
        if callable(response) and not isinstance(response, Exception):
            response = response(system, prompt, schema)
        if isinstance(response, Exception):
            raise response
        return ModelResult(
            data=response, model="fake", latency_ms=0, input_tokens=0, output_tokens=0, cost_usd=0.0
        )


def model_from_spec(spec: str, effort: str = "low") -> StructuredModel:
    """A model from a ``provider:model`` spec, as written in config."""
    provider, _, model = spec.partition(":")
    if provider != "anthropic" or not model:
        raise ValueError(f"unsupported model spec {spec!r}; expected anthropic:<model-id>")
    return AnthropicModel(model=model, effort=effort)


def model_from_env(role: str) -> StructuredModel | None:
    """The model configured for a role, e.g. ADR_DECOMPOSER_MODEL=anthropic:claude-opus-5-5
    and ADR_DECOMPOSER_EFFORT=low. Unset means the role is off. The daemon reads
    roles from the project config (adr/config.py), where these act as overrides."""
    spec = os.environ.get(f"ADR_{role.upper()}_MODEL")
    if not spec:
        return None
    return model_from_spec(spec, os.environ.get(f"ADR_{role.upper()}_EFFORT", "low"))
