from __future__ import annotations

import http.server
import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from adr.config import DecisionRole
from adr.verify.decision_models import build_decision_model
from adr.verify.decision_models.base import CachedDecisions, choice_from
from adr.verify.decision_models.llm_fallback import LLMFallback
from adr.verify.decision_models.vendors import JevDecisions, OpenAIDecisions
from adr.verify.evidence import EvidenceItem, Packet
from adr.verify.gateway import FakeModel, ModelError
from adr.verify.judge import Judge

PACKET = Packet(
    claim="The new test exercises completion, not just acceptance",
    claim_kind="evidence_validity",
    question="Does the test assert the upload completes?",
    items=[EvidenceItem("reproducing_test_source", "t", "def test_x(): ...", "h1")],
)


def test_choice_from_abstains_near_half() -> None:
    assert [choice_from(p, 0.1) for p in (0.9, 0.6, 0.55, 0.4, 0.1)] == [
        "supported",
        "supported",
        "uncertain",
        "refuted",
        "refuted",
    ]


def test_llm_fallback() -> None:
    fake = FakeModel({"probability": 0.92}, {"probability": 1.5})
    model = LLMFallback(fake)
    d = model.decide(PACKET, 5)
    assert (d.choice, d.score) == ("supported", 0.92)
    assert '"h1"' in fake.calls[0]["prompt"]  # the packet travels as data in the prompt
    assert PACKET.claim not in fake.calls[0]["system"]
    with pytest.raises(ModelError, match="bad probability"):
        model.decide(PACKET, 5)


def test_judge_must_cite_its_evidence() -> None:
    fake = FakeModel(
        {
            "choice": "supported",
            "probability": 0.9,
            "reason": "It asserts completed.",
            "evidence_hashes": ["h1"],
        },
        {
            "choice": "supported",
            "probability": 0.9,
            "reason": "Looks right.",
            "evidence_hashes": [],
        },
        {"choice": "refuted", "probability": 0.1, "reason": "x", "evidence_hashes": ["nope"]},
    )
    judge = Judge(fake)
    assert judge.judge(PACKET, 5).choice == "supported"
    no_cite = judge.judge(PACKET, 5)
    assert no_cite.choice == "uncertain" and "cited no evidence" in no_cite.reason
    assert judge.judge(PACKET, 5).choice == "uncertain"  # cited a hash it wasn't given


class _Stub(http.server.BaseHTTPRequestHandler):
    reply: dict[str, Any] = {}
    seen: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append({"path": self.path, **body})
        out = json.dumps(type(self).reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def stub() -> Iterator[str]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Stub.seen = []
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_jev_contract(stub: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADR_JEV_TOKEN", "t")
    _Stub.reply = {
        "model": "jev-1.13",
        "answers": {"claim_holds": {"type": "noul", "noul": 0.97}},
        "usage": {"input_tokens": 1000, "output_tokens": 1},
    }
    d = JevDecisions("jev-1.13", stub).decide(PACKET, 5)
    assert (d.choice, d.score, d.model) == ("supported", 0.97, "jev-1.13")
    assert d.cost_usd == pytest.approx(0.042 * 1000 / 1_000_000)
    sent = _Stub.seen[0]
    assert sent["path"] == "/v1/systemone"
    assert sent["questions"]["claim_holds"]["type"] == "noul"
    # The criteria answer the packet's question; they don't restate "the claim holds".
    criteria = sent["questions"]["claim_holds"]["criteria"]
    assert "answer to the question is yes" in criteria["true"]
    assert "claim holds" not in json.dumps(criteria)
    assert json.loads(sent["state"])["claim"] == PACKET.claim


def test_openai_decisions_contract(stub: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "t")
    _Stub.reply = {"answers": [{"type": "predicate", "name": "claim_holds", "probability": 0.08}]}
    d = OpenAIDecisions("gpt-6-luna", stub).decide(PACKET, 5)
    assert (d.choice, d.score) == ("refuted", 0.08)
    assert d.cost_usd is None  # no usage in the reply: unknown, not $0
    sent = _Stub.seen[0]
    assert sent["path"] == "/v1/decisions"
    assert sent["questions"] == [
        {
            "type": "predicate",
            "name": "claim_holds",
            "instructions": sent["questions"][0]["instructions"],
        }
    ]
    _Stub.reply = {"answers": [{"type": "refusal", "name": "claim_holds"}]}
    with pytest.raises(ModelError, match="refused"):
        OpenAIDecisions("gpt-6-luna", stub).decide(PACKET, 5)


def test_build_and_cache(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="endpoint"):
        build_decision_model(DecisionRole(backend="jev", model="jev"))
    model = build_decision_model(
        DecisionRole(backend="openai_decisions", model="gpt-6-luna"), cache_dir=tmp_path
    )
    assert isinstance(model, CachedDecisions) and model.name == "openai_decisions:gpt-6-luna"
    fake = LLMFallback(FakeModel({"probability": 0.2}))
    cached = CachedDecisions(fake, tmp_path)
    first, again = cached.decide(PACKET, 5), cached.decide(PACKET, 5)
    assert first.score == again.score == 0.2 and again.cached and again.cost_usd == 0.0


@pytest.mark.skipif(
    not (os.environ.get("ADR_JEV_TOKEN") and os.environ.get("ADR_JEV_ENDPOINT")),
    reason="live Jev test: set ADR_JEV_TOKEN and ADR_JEV_ENDPOINT",
)
def test_jev_live() -> None:
    d = JevDecisions(
        os.environ.get("ADR_JEV_MODEL", "jev-latest"), os.environ["ADR_JEV_ENDPOINT"]
    ).decide(PACKET, 10)
    assert 0 <= d.score <= 1


@pytest.mark.skipif(
    not os.environ.get("ADR_OPENAI_DECISIONS_TOKEN"),
    reason="live OpenAI Decisions test: set ADR_OPENAI_DECISIONS_TOKEN",
)
def test_openai_decisions_live() -> None:
    d = OpenAIDecisions("gpt-6-luna", api_key_env="ADR_OPENAI_DECISIONS_TOKEN").decide(PACKET, 10)
    assert 0 <= d.score <= 1


def test_each_backend_has_its_own_prompt_version(tmp_path: Path) -> None:

    jev = JevDecisions("jev-latest", "https://api.example")
    openai = OpenAIDecisions("gpt-6-luna")
    assert (jev.prompt_version, openai.prompt_version) == ("t2-jev-2", "t2-openai-decisions-1")
    assert CachedDecisions(jev, tmp_path).prompt_version == "t2-jev-2"
    # A new prompt version never reuses answers cached under the old one.
    assert jev.prompt_version in jev.cache_id and openai.prompt_version in openai.cache_id
