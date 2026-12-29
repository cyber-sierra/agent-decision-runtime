"""R2 inside a run: T2's relevance check on new claims, the critic's review at task
start, and its one challenge when ADR would let the agent stop."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.core.verdict import Verdict
from adr.runtime import Runtime
from adr.verify.decision_models.base import Decision
from adr.verify.evidence import Packet
from adr.verify.gateway import FakeModel, ModelError
from tests.test_decomposer_runtime import Session, _claim

STATUS = ("file_contains", {"path": "app/upload.py", "pattern": "processing"})  # holds
INVENTED = ("file_exists", {"path": "app/audit_log.py"})  # never created


class FakeDecisions:
    """T2: says the request doesn't require any claim whose text contains "audit"."""

    name = "fake:decisions"

    def __init__(self) -> None:
        self.packets: list[Packet] = []

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        self.packets.append(packet)
        p = 0.05 if "audit" in packet.claim.lower() else 0.95
        choice = "refuted" if p < 0.4 else "supported"
        return Decision(choice, p, 5, 0.0001, "fake-t2")  # type: ignore[arg-type]


class CriticSession(Session):
    def __init__(
        self,
        runtime: Runtime,
        tmp_path: Path,
        decomposer: FakeModel | None = None,
        critic: FakeModel | None = None,
        t2: FakeDecisions | None = None,
    ) -> None:
        self.rt = Runtime(
            runtime.store,
            runtime.artifacts,
            {"claude_code": "gate"},
            decomposer_model=decomposer,
            decision_model=t2,
            critic_model=critic,
            claims_in_background=False,
        )
        self.workdir = tmp_path


def _decomposed(*claims: dict[str, Any]) -> FakeModel:
    return FakeModel({"claims": list(claims)})


def _review(
    missing: list[dict[str, Any]] = (), issues: list[dict[str, str]] = ()
) -> dict[str, Any]:  # type: ignore[assignment]
    return {"missing": list(missing), "issues": list(issues)}


def _objection(claim: str, problem: str, kind: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "claim": claim,
        "problem": problem,
        "check": {"kind": kind, "params_json": json.dumps(params)},
    }


def _claims(rt: Runtime) -> dict[str, dict[str, Any]]:
    return {c["claim_id"]: json.loads(c["claim_json"]) for c in rt.store.latest_claims("s")}


def _checks(rt: Runtime, tier: str) -> list[dict[str, Any]]:
    return [c for c in rt.store.checks_for_run("s") if c["tier"] == tier]


def _done(s: Session) -> Verdict:
    s.prove_template_claims()
    return s.stop()


def test_relevance_check_keeps_an_invented_requirement_from_blocking(
    runtime: Runtime, tmp_path: Path
) -> None:
    claims = (
        _claim("status", [STATUS], text="Completed uploads are marked processing."),
        _claim("audit", [INVENTED], text="Every upload writes an audit log entry."),
    )
    t2 = FakeDecisions()
    s = CriticSession(runtime, tmp_path, decomposer=_decomposed(*claims), t2=t2)
    s.start()
    by_id = _claims(s.rt)
    assert by_id["s/d/audit"]["required"] is False and by_id["s/d/status"]["required"] is True
    checks = _checks(s.rt, "relevance")
    assert [c["result"].split(":")[0] for c in checks] == ["supported", "refuted"]
    assert t2.packets[0].items[0].kind == "request"  # judged against the request alone
    assert _done(s).decision == "allow"  # the invented claim advises at most


def test_without_t2_new_claims_are_unvetted_and_block(runtime: Runtime, tmp_path: Path) -> None:
    claims = (_claim("audit", [INVENTED], text="Every upload writes an audit log entry."),)
    s = CriticSession(runtime, tmp_path, decomposer=_decomposed(*claims))
    s.start()
    assert _checks(s.rt, "relevance") == []
    verdict = _done(s)
    assert verdict.decision == "block" and verdict.claim_ids == ["s/d/audit"]


def test_the_critic_review_adds_missing_claims_and_notes_issues(
    runtime: Runtime, tmp_path: Path
) -> None:
    marked = ("file_contains", {"path": "app/upload.py", "pattern": "status"})
    missing = _claim("marks", [marked], text="Completed uploads get a status.")
    critic = FakeModel(
        _review(
            [missing, {"id": "bad"}],
            [
                {"claim": "s/d/status", "problem": "restates a template"},
                {"claim": "x", "problem": "vague"},
            ],
        )
    )
    s = CriticSession(
        runtime,
        tmp_path,
        decomposer=_decomposed(_claim("status", [STATUS])),
        critic=critic,
        t2=FakeDecisions(),
    )
    s.start()
    added = _claims(s.rt)["s/c/marks"]
    assert added["source"] == "critic" and added["template_key"].endswith("/critic:file_contains")
    # The critic saw the templates and the decomposer's claims.
    assert "s/d/status" in critic.calls[0]["prompt"] and "original" in critic.calls[0]["prompt"]
    [check] = _checks(s.rt, "critic")
    assert check["result"].startswith("added 1 claims; 2 issues; dropped 1:")
    issues = [json.loads(o["objection_json"]) for o in s.rt.store.objections_for_run("s")]
    assert [(i["stage"], i["problem"]) for i in issues] == [
        ("review", "restates a template"),
        ("review", "vague"),
    ]
    assert [o["claim_id"] for o in s.rt.store.objections_for_run("s")] == ["s/d/status", "*"]
    # Its new claim went through the relevance check too.
    assert [c["claim_id"] for c in _checks(s.rt, "relevance")] == ["s/d/status", "s/c/marks"]


def test_a_challenge_that_holds_up_blocks_the_stop_once(runtime: Runtime, tmp_path: Path) -> None:
    objection = _objection(
        "s/d/status",
        "The status is set to processing, not completed.",
        "file_contains",
        {"path": "app/upload.py", "pattern": "completed"},
    )
    critic = FakeModel(_review(), {"objections": [objection]})
    s = CriticSession(
        runtime, tmp_path, decomposer=_decomposed(_claim("status", [STATUS])), critic=critic
    )
    s.start()
    verdict = _done(s)
    assert verdict.decision == "block" and verdict.claim_ids == ["s/o/0"]
    assert verdict.feedback is not None and "The critic objected" in verdict.feedback
    added = _claims(s.rt)["s/o/0"]
    assert added["source"] == "critic" and added["status"] == "refuted"
    assert added["template_key"].endswith("/objection:file_contains")
    [o] = [json.loads(o["objection_json"]) for o in s.rt.store.objections_for_run("s")]
    assert o["stage"] == "challenge" and o["objection_claim"] == "s/o/0"
    # One round: fixing it lets the agent stop, with no second challenge.
    s.edit("app/upload.py", "status = 'completed'  # was processing\n")
    s.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n9 passed in 1.0s", 0)
    assert s.stop().decision == "allow"
    assert len(critic.calls) == 2


def test_an_answered_objection_lets_the_stop_through(runtime: Runtime, tmp_path: Path) -> None:
    objection = _objection("s/d/status", "Is the status set at all?", *STATUS)
    critic = FakeModel(_review(), {"objections": [objection]})
    s = CriticSession(
        runtime, tmp_path, decomposer=_decomposed(_claim("status", [STATUS])), critic=critic
    )
    s.start()
    assert _done(s).decision == "allow"
    assert _claims(s.rt)["s/o/0"]["status"] == "supported"


def test_challenge_limits_and_failures(runtime: Runtime, tmp_path: Path) -> None:
    four = [_objection("s/d/status", f"doubt {i}", *STATUS) for i in range(4)]
    stranger = _objection("s/d/nope", "unknown claim", *STATUS)
    critic = FakeModel(_review(), {"objections": [*four, stranger]})
    s = CriticSession(
        runtime, tmp_path, decomposer=_decomposed(_claim("status", [STATUS])), critic=critic
    )
    s.start()
    assert _done(s).decision == "allow"
    [_, challenge] = _checks(s.rt, "critic")
    assert challenge["result"].startswith("3 objections to")
    assert "over 3 objections" in challenge["result"] and "unknown claim" in challenge["result"]


def test_a_failing_critic_never_stops_the_run(runtime: Runtime, tmp_path: Path) -> None:
    critic = FakeModel(ModelError("down"), ModelError("down"))
    s = CriticSession(runtime, tmp_path, critic=critic)
    s.start()
    assert _done(s).decision == "allow"  # templates proven; the critic added nothing
    assert len(critic.calls) == 2  # the review, and the one challenge
    assert [c["result"] for c in _checks(s.rt, "critic")] == ["error: down", "error: down"]
    assert s.rt.store.objections_for_run("s") == []


def test_policy_guidance_and_limits_reach_the_models(runtime: Runtime, tmp_path: Path) -> None:
    from adr.claims.decomposer import Decomposer
    from adr.critic.critic import Critic
    from adr.policy.schema import CriticPolicy, DecomposerPolicy

    decomposer_model = FakeModel({"claims": []})
    limits = DecomposerPolicy(guidance="Always name the test that proves the fix.")
    Decomposer(decomposer_model, limits).decompose("r", "Fix it.", "bugfix", [], None)
    assert "Always name the test that proves the fix." in decomposer_model.calls[0]["system"]

    from adr.core.claims import Claim

    three = [_objection("s/d/status", f"doubt {i}", *STATUS) for i in range(3)]
    critic_model = FakeModel({"objections": three})
    policy = CriticPolicy(max_objections=2, guidance="Be brief.")
    critic = Critic(critic_model, DecomposerPolicy(), policy)
    target = Claim(
        id="s/d/status",
        run_id="s",
        text="Status is set.",
        kind="state",
        source="request",
        required=True,
        risk="high",
        status="supported",
        template_key="bugfix/state/decomposed:file_contains",
    )
    result = critic.challenge("Fix it.", [target])
    assert len(result.objections) == 2 and "over 2 objections" in result.dropped[0]
    assert "Be brief." in critic_model.calls[0]["system"]
    assert "At most 2 objections per claim." in critic_model.calls[0]["prompt"]


def test_the_critic_may_name_claims_by_text_or_bracketed_id() -> None:
    from adr.core.claims import Claim
    from adr.critic.critic import Critic
    from adr.policy.schema import DecomposerPolicy

    target = Claim(
        id="s/d/status",
        run_id="s",
        text="Completed uploads are marked completed.",
        kind="state",
        source="request",
        required=True,
        risk="high",
        status="supported",
        template_key="bugfix/state/decomposed:file_contains",
    )
    by_text = _objection(f"  {target.text.upper()} ", "doubt", *STATUS)  # case and spaces aside
    by_bracket = _objection("[s/d/status]", "doubt", *STATUS)
    critic = Critic(FakeModel({"objections": [by_text, by_bracket]}), DecomposerPolicy())
    result = critic.challenge("Fix it.", [target])
    assert [o.claim_id for o in result.objections] == ["s/d/status", "s/d/status"]
    assert result.dropped == []


def test_the_relevance_question_keeps_proof_and_preservation_claims(
    runtime: Runtime, tmp_path: Path
) -> None:
    from adr.runtime import RELEVANCE_QUESTION

    t2 = FakeDecisions()
    s = CriticSession(runtime, tmp_path, decomposer=_decomposed(_claim("status", [STATUS])), t2=t2)
    s.start()
    assert t2.packets[0].question == RELEVANCE_QUESTION
    assert (
        "a test proving the fix" in RELEVANCE_QUESTION and "must keep it true" in RELEVANCE_QUESTION
    )


def test_the_critic_sees_and_adds_failure_modes(runtime: Runtime, tmp_path: Path) -> None:
    edge = {
        **_claim(
            "edge",
            [("file_exists", {"path": "app/upload.py"})],
            text="An empty upload still finishes.",
        ),
        "failure_mode": "boundary",
    }
    critic = FakeModel(_review([edge]))
    s = CriticSession(
        runtime,
        tmp_path,
        decomposer=_decomposed({**_claim("status", [STATUS]), "failure_mode": "regression"}),
        critic=critic,
    )
    s.start()
    added = _claims(s.rt)["s/c/edge"]
    assert (added["source"], added["failure_mode"]) == ("critic", "boundary")
    assert added["template_key"].endswith("/mode:boundary")
    prompt = critic.calls[0]["prompt"]
    assert "failure mode regression" in prompt  # it sees which modes are covered
    assert "Failure-mode categories (labels):" in prompt


def test_secrets_in_prompts_never_reach_a_model(runtime: Runtime, tmp_path: Path) -> None:
    secret = "ghp_" + "a1B2" * 9
    decomposer = FakeModel({"claims": [_claim("status", [STATUS])]}, {"claims": []})
    critic = FakeModel(_review(), _review(), {"objections": []})
    t2 = FakeDecisions()
    s = CriticSession(runtime, tmp_path, decomposer=decomposer, critic=critic, t2=t2)
    s.start(f"Fix the failing upload. Token: {secret}")
    s.start(f"Also log it, with {secret}")
    _done(s)
    assert len(decomposer.calls) == 2 and len(critic.calls) == 3 and t2.packets
    sent = str(decomposer.calls) + str(critic.calls) + str(t2.packets)
    assert secret not in sent
    assert "Fix the failing upload" in sent and "[REDACTED]" in sent
