"""The model gateway: one interface for every role that needs a model's structured
output (decomposer, judge, critic, and the LLM fallback for decisions), with a
provider behind it: Anthropic, or any OpenAI-compatible chat API.

Callers pass a JSON schema and get back a dict that matches it, or a ModelError.
They never see free text, so tool output or a request can't steer them through
prose (design: "Evidence as data").
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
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
    cached: bool = False  # served from the response cache: no new spend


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


class OpenAICompatibleModel:
    """Any OpenAI-compatible chat completions API with JSON-schema structured
    output: OpenAI itself, or another provider at ``base_url``. The key is read
    from the environment variable ``api_key_env`` at call time; ADR never stores
    it. Standard library HTTP only, so the gateway adds no dependency."""

    def __init__(
        self,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        api_key_env: str = "OPENAI_API_KEY",
        provider: str = "openai",
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.name = f"{provider}:{model}"

    def generate(
        self, *, system: str, prompt: str, schema: dict[str, Any], max_tokens: int, timeout_s: float
    ) -> ModelResult:
        key = os.environ.get(self.api_key_env)
        if not key:
            raise ModelError(f"{self.api_key_env} is not set")
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "adr_output", "strict": True, "schema": schema},
            },
        }
        start = time.monotonic()
        response = post_json(f"{self.base_url}/chat/completions", body, key, timeout_s)
        latency_ms = int((time.monotonic() - start) * 1000)
        try:
            choice = response["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"unexpected response shape: {exc}") from exc
        if message.get("refusal"):
            raise ModelError(f"refused: {message['refusal']}")
        if choice.get("finish_reason") == "length":
            raise ModelError("output truncated at max_tokens")
        try:
            data = json.loads(message.get("content") or "")
        except json.JSONDecodeError as exc:
            raise ModelError(f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ModelError("output is not a JSON object")
        usage = response.get("usage") or {}
        served = str(response.get("model") or self.model)
        tokens_in, tokens_out = (
            int(usage.get("prompt_tokens", 0)),
            int(usage.get("completion_tokens", 0)),
        )
        return ModelResult(
            data=data,
            model=served,
            latency_ms=latency_ms,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cost_usd=cost_usd(served, tokens_in, tokens_out),
        )


def post_json(url: str, body: dict[str, Any], key: str, timeout_s: float) -> dict[str, Any]:
    """POST a JSON body with a bearer key; the decoded JSON reply, or ModelError."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as reply:  # noqa: S310 - https from config
            data = json.loads(reply.read())
    except urllib.error.HTTPError as exc:
        raise ModelError(f"HTTP {exc.code}: {exc.read()[:300]!r}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise ModelError(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(data, dict):
        raise ModelError("reply is not a JSON object")
    return data


class CachedModel:
    """A model whose answers are kept on disk, keyed by the exact inputs (model,
    role, system prompt, prompt, schema). The prompt holds the prompt version and
    the evidence packet, so the key changes when either does. Replays and
    calibration reuse answers instead of paying again, and tests replay recorded
    answers (cassettes) with no network."""

    def __init__(self, inner: StructuredModel, cache_dir: Path, role: str) -> None:
        self.inner = inner
        self.name = inner.name
        self.cache_dir = cache_dir
        self.role = role

    def key(self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int) -> str:
        raw = json.dumps([self.name, self.role, system, prompt, schema, max_tokens], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    def generate(
        self, *, system: str, prompt: str, schema: dict[str, Any], max_tokens: int, timeout_s: float
    ) -> ModelResult:
        path = self.cache_dir / f"{self.key(system, prompt, schema, max_tokens)}.json"
        try:
            hit = json.loads(path.read_text())
            return ModelResult(**{**hit, "cost_usd": 0.0, "cached": True})
        except (FileNotFoundError, json.JSONDecodeError, TypeError):
            pass
        result = self.inner.generate(
            system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, timeout_s=timeout_s
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(asdict(result)))
        os.replace(tmp, path)
        return result


PROVIDERS = ("anthropic", "openai")


def model_from_spec(
    spec: str,
    effort: str = "low",
    base_url: str | None = None,
    api_key_env: str | None = None,
) -> StructuredModel:
    """A model from a ``provider:model`` spec, as written in config. ``openai``
    also covers any OpenAI-compatible API, given its ``base_url`` and key env var."""
    provider, _, model = spec.partition(":")
    if provider not in PROVIDERS or not model:
        raise ValueError(f"unsupported model spec {spec!r}; expected anthropic:<id> or openai:<id>")
    if provider == "anthropic":
        return AnthropicModel(model=model, effort=effort)
    return OpenAICompatibleModel(
        model,
        base_url=base_url or "https://api.openai.com/v1",
        api_key_env=api_key_env or "OPENAI_API_KEY",
    )


def model_family(spec: str) -> str:
    """The model family behind a spec or a model id, for the same-family warning:
    a judge from the agent's own family shares its blind spots."""
    model = spec.partition(":")[2] or spec
    for family in ("claude", "gpt", "gemini", "llama", "mistral", "qwen", "deepseek"):
        if family in model.lower():
            return family
    return spec.partition(":")[0] if ":" in spec else model.lower()
