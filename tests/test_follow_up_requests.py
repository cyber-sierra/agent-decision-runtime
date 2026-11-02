"""Every prompt the user sends in a session is a request: a follow-up gets its own
claims beside the earlier ones, an earlier open claim the user withdraws stops
blocking, and a follow-up's preparation queues behind the first one's."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from adr.core.verdict import Verdict
from adr.runtime import Runtime
from adr.verify.decision_models.base import Decision
from adr.verify.evidence import Packet
from adr.verify.gateway import FakeModel
from tests.test_background_claims import BackgroundSession, _request_claims
from tests.test_critic_runtime import CriticSession, _checks, _claims, _objection, _review
from tests.test_decomposer_runtime import REQUEST, Session, _claim

STATUS = ("file_contains", {"path": "app/upload.py", "pattern": "processing"})
RETRY = ("file_contains", {"path": "app/upload.py", "pattern": "retry"})
FOLLOW_UP = "Also retry a failed upload once."


class Replies:
    """A decomposer that answers each call with the next reply, keeping the prompts."""

    def __init__(self, *replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def __call__(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        return {"claims": self.replies.pop(0)}

    def model(self) -> FakeModel:
        return FakeModel(*[self] * len(self.replies))  # it takes one response per call


class Withdrawn:
    """T2: every new claim belongs; an earlier claim is unwanted once a later request
    says "never mind"."""

    name = "fake:decisions"

    def __init__(self) -> None:
        self.packets: list[Packet] = []

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        self.packets.append(packet)
        dropped = "never mind" in packet.items[0].text.lower() and "still want" in packet.question
        return Decision(
            "refuted" if dropped else "supported", 0.05 if dropped else 0.95, 5, 0.0, "t2"
        )  # type: ignore[arg-type]


def _ask(s: Session, request: str) -> Verdict:
    return s.send(
        {"checkpoint": "task_start", "task": {"request": request, "workdir": str(s.workdir)}}
    )


def test_a_follow_up_adds_its_own_claims_and_keeps_the_earlier_ones(
    runtime: Runtime, tmp_path: Path
) -> None:
    replies = Replies(
        [_claim("status", [STATUS], text="Completed uploads are marked processing.")],
        [_claim("status", [RETRY], text="A failed upload is retried once.")],  # same model id
    )
    s = CriticSession(runtime, tmp_path, decomposer=replies.model())
    s.start()
    _ask(s, FOLLOW_UP)
    ids = [i for i, c in _claims(s.rt).items() if c["source"] == "request"]
    assert ids == ["s/d/status", "s/d2/status"]  # no collision with the first request's
    # The decomposer read the whole session and was told what is already covered.
    assert "Request 2 of 2 (latest):\n" + FOLLOW_UP in replies.prompts[1]
    assert "- Completed uploads are marked processing." in replies.prompts[1]
    assert s.rt._contexts["s"].request.startswith("Request 1 of 2:\n" + REQUEST)  # type: ignore[union-attr]

    s.prove_template_claims()
    assert s.stop().decision == "block"  # the follow-up's claim doesn't hold yet
    s.edit("app/upload.py", "status = 'processing'  # retry once\n")
    s.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n9 passed in 1.0s", 0)
    assert s.stop().decision == "allow"


def test_the_same_prompt_again_adds_nothing(runtime: Runtime, tmp_path: Path) -> None:
    replies = Replies([_claim("status", [STATUS])])
    s = CriticSession(runtime, tmp_path, decomposer=replies.model())
    s.start()
    s.start()
    assert len(replies.prompts) == 1


def test_an_earlier_claim_the_user_withdraws_stops_blocking(
    runtime: Runtime, tmp_path: Path
) -> None:
    replies = Replies(
        [_claim("retry", [RETRY], text="A failed upload is retried once.")],
        [],  # the follow-up asks for nothing new
    )
    t2 = Withdrawn()
    s = CriticSession(runtime, tmp_path, decomposer=replies.model(), t2=t2)
    s.start()
    _ask(s, "Never mind the retry, just fix the status.")
    assert _claims(s.rt)["s/d/retry"]["required"] is False
    [asked] = _checks(s.rt, "still_wanted")
    assert asked["claim_id"] == "s/d/retry" and asked["result"].startswith("refuted")
    s.prove_template_claims()
    # T2 is uncalibrated, so the withdrawal is put to the user once, then not again.
    asked_user = s.stop()
    assert asked_user.downgraded_from == "ask_human" and "still want" in (asked_user.feedback or "")
    assert asked_user.claim_ids == ["s/d/retry"]
    assert s.stop().decision == "allow"


def test_a_follow_up_queues_behind_the_first_request_in_the_background(
    runtime: Runtime, tmp_path: Path
) -> None:
    release = threading.Event()

    def slow_then_fast(system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        if FOLLOW_UP not in prompt:  # the first request waits until released
            assert release.wait(10)
            return {"claims": [_claim("status", [STATUS])]}
        return {"claims": [_claim("retry", [RETRY])]}

    s = BackgroundSession(runtime, FakeModel(slow_then_fast, slow_then_fast), tmp_path)
    s.start()
    _ask(s, FOLLOW_UP)
    s.rt._contexts["s"].pending[1].result(5)  # the follow-up is ready first
    s.bash("ls", "app", 0)
    assert _request_claims(s.rt) == []  # but waits for the first
    s.prove_template_claims()
    threading.Timer(0.3, release.set).start()
    assert s.stop().decision == "block"  # the stop waited for both; retry doesn't hold
    assert _request_claims(s.rt) == ["s/d/status", "s/d2/retry"]


def test_a_follow_up_gets_its_own_challenge_with_fresh_objection_ids(
    runtime: Runtime, tmp_path: Path
) -> None:
    held = _objection("s/d/status", "Is the status set at all?", *STATUS)
    critic = FakeModel(_review(), {"objections": [held]}, _review(), {"objections": [held]})
    replies = Replies([_claim("status", [STATUS])], [])
    s = CriticSession(runtime, tmp_path, decomposer=replies.model(), critic=critic)
    s.start()
    s.prove_template_claims()
    assert s.stop().decision == "allow"
    _ask(s, FOLLOW_UP)
    assert s.stop().decision == "allow"
    assert [i for i in _claims(s.rt) if "/o/" in i] == ["s/o/0", "s/o/1"]
    assert len(critic.calls) == 4  # a review and a challenge per request
