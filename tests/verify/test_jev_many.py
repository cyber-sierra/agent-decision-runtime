"""Jev's batch call: several yes/no questions about one packet in one request."""

from __future__ import annotations

from typing import Any

import pytest

from adr.verify.decision_models import vendors
from adr.verify.decision_models.base import CachedDecisions
from adr.verify.decision_models.vendors import JevDecisions
from adr.verify.evidence import Packet
from adr.verify.gateway import ModelError


def _jev(monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any]) -> tuple[JevDecisions, list[Any]]:
    sent: list[Any] = []

    def post(url: str, body: dict[str, Any], key: str, timeout_s: float) -> dict[str, Any]:
        sent.append((url, body))
        return reply

    monkeypatch.setattr(vendors, "post_json", post)
    monkeypatch.setenv("TYPE_SAFE_API_KEY", "k")
    return JevDecisions("jev-latest", "https://jev.test", "TYPE_SAFE_API_KEY"), sent


PACKET = Packet("a sentence", "statement", "")
QUESTIONS = {"asserts": "Is it done?", "plan": "Is it a plan?"}


def test_one_request_carries_every_question_and_each_gets_its_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = {
        "model": "jev-1.14.0",
        "answers": {
            "asserts": {"type": "noul", "noul": 0.97},
            "plan": {"type": "noul", "noul": 0.04},
        },
        "usage": {"input_tokens": 1_000_000},
    }
    jev, sent = _jev(monkeypatch, reply)
    out = jev.decide_many(PACKET, QUESTIONS, 5)
    assert len(sent) == 1 and sent[0][0] == "https://jev.test/v1/systemone"
    asked = sent[0][1]["questions"]
    assert set(asked) == {"asserts", "plan"} and asked["plan"]["instructions"] == "Is it a plan?"
    assert asked["asserts"]["type"] == "noul"
    assert (out["asserts"].choice, out["plan"].choice) == ("supported", "refuted")
    assert out["asserts"].score == 0.97 and out["asserts"].model == "jev-1.14.0"
    costs = [d.cost_usd for d in out.values()]
    assert costs[0] == costs[1] and costs[0] is not None and costs[0] > 0  # split evenly


def test_a_refusal_or_a_missing_answer_is_a_model_error(monkeypatch: pytest.MonkeyPatch) -> None:
    jev, _ = _jev(monkeypatch, {"answers": {"asserts": {"type": "refusal"}}})
    with pytest.raises(ModelError, match="refused"):
        jev.decide_many(PACKET, QUESTIONS, 5)
    jev, _ = _jev(monkeypatch, {"answers": {"asserts": {"type": "noul", "noul": 0.9}}})
    with pytest.raises(ModelError):  # "plan" has no answer
        jev.decide_many(PACKET, QUESTIONS, 5)


def test_the_cache_wrapper_passes_a_batch_through_only_when_the_backend_has_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    jev, _ = _jev(monkeypatch, {})
    assert hasattr(CachedDecisions(jev, tmp_path), "decide_many")

    class Plain:
        name, prompt_version = "plain", "x"

        def decide(self, packet: Packet, timeout_s: float) -> Any: ...

    assert not hasattr(CachedDecisions(Plain(), tmp_path), "decide_many")
