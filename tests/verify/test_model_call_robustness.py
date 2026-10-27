"""Review findings on PR #10: model replies, timeouts, cache keys and redaction."""

from __future__ import annotations

import http.server
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from adr.verify.decision_models.base import CachedDecisions
from adr.verify.decision_models.llm_fallback import LLMFallback
from adr.verify.decision_models.vendors import JevDecisions, OpenAIDecisions
from adr.verify.deterministic.ledger import Ledger
from adr.verify.evidence import EvidenceSource, Packet, build_packet
from adr.verify.gateway import (
    AnthropicModel,
    CachedModel,
    FakeModel,
    ModelError,
    OpenAICompatibleModel,
    post_json,
)
from adr.verify.judge import Judge

PACKET = Packet("claim", "evidence_validity", "q")


@pytest.mark.parametrize(
    ("backend", "reply"),
    [
        ("jev", {"answers": {"claim_holds": "yes"}}),
        ("jev", {"answers": ["x"]}),
        ("jev", {"answers": {"claim_holds": {"type": "noul", "noul": True}}}),
        ("openai", {"answers": ["x"]}),
        ("openai", {"answers": {"a": 1}}),
        ("openai", {"answers": [{"name": "claim_holds", "probability": "high"}]}),
    ],
)
def test_malformed_vendor_replies_are_model_errors(
    backend: str, reply: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADR_JEV_TOKEN", "t")
    monkeypatch.setenv("OPENAI_API_KEY", "t")
    model = (
        JevDecisions("jev", "https://e") if backend == "jev" else OpenAIDecisions("m", "https://e")
    )
    with (
        mock.patch("adr.verify.decision_models.vendors.post_json", return_value=reply),
        pytest.raises(ModelError),
    ):
        model.decide(PACKET, 1)


@pytest.mark.parametrize(
    "reply",
    [
        {"choices": [{"message": None}]},
        {"choices": "x"},
        {"choices": []},
    ],
)
def test_malformed_chat_replies_are_model_errors(
    reply: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "t")
    with mock.patch("adr.verify.gateway.post_json", return_value=reply), pytest.raises(ModelError):
        OpenAICompatibleModel("gpt-6").generate(
            system="s", prompt="p", schema={}, max_tokens=5, timeout_s=1
        )


def test_odd_usage_keeps_the_answer_with_an_unknown_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "t")
    reply = {"choices": [{"message": {"content": '{"a": 1}'}}], "usage": [1]}
    with mock.patch("adr.verify.gateway.post_json", return_value=reply):
        r = OpenAICompatibleModel("gpt-6").generate(
            system="s", prompt="p", schema={}, max_tokens=5, timeout_s=1
        )
    assert r.data == {"a": 1} and r.cost_usd is None


def test_boolean_probabilities_are_rejected() -> None:
    with pytest.raises(ModelError):
        LLMFallback(FakeModel({"probability": True})).decide(PACKET, 1)
    with pytest.raises(ModelError):
        Judge(
            FakeModel(
                {"choice": "supported", "probability": True, "reason": "", "evidence_hashes": []}
            )
        ).judge(PACKET, 1)


class _Slow(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        time.sleep(1.0)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def slow_server() -> Iterator[str]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_a_timeout_may_be_billed(slow_server: str) -> None:
    with pytest.raises(ModelError) as exc:
        post_json(slow_server, {}, "k", timeout_s=0.2)
    assert exc.value.maybe_billed


def test_cache_keys_include_what_changes_the_answer(tmp_path: Path) -> None:
    def key(inner: Any) -> str:
        return CachedModel(inner, tmp_path, "judge").key("s", "p", {}, 10)

    assert key(AnthropicModel("m", effort="low")) != key(AnthropicModel("m", effort="high"))
    assert key(OpenAICompatibleModel("m", base_url="https://a")) != key(
        OpenAICompatibleModel("m", base_url="https://b")
    )
    low = CachedDecisions(LLMFallback(FakeModel({"probability": 0.55}), abstain=0.0), tmp_path)
    high = CachedDecisions(LLMFallback(FakeModel({"probability": 0.55}), abstain=0.1), tmp_path)
    assert low.decide(PACKET, 1).choice == "supported"
    assert high.decide(PACKET, 1).choice == "uncertain"  # not the other threshold's cached choice


def test_claim_and_question_are_redacted_before_leaving() -> None:
    secret = "ghp_" + "a" * 36
    packet = build_packet(
        f"Deploy uses {secret}", "outcome", f"Is {secret} valid?", [], EvidenceSource(Ledger())
    )
    assert secret not in packet.to_json()
