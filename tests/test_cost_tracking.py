"""A model call that succeeds but whose price isn't in the gateway's table (an
OpenAI judge, found live: PRICES_PER_MTOK only has Anthropic models) must not be
treated as billing-uncertain. Confused with that, it used to silently disable
every later paid check for the rest of the run, with no sign of it beyond a
vague note in the run's outcome."""

from __future__ import annotations

import json
from pathlib import Path

from adr.runtime import Runtime
from adr.verify.decision_models.base import Decision
from adr.verify.evidence import Packet
from adr.verify.gateway import ModelResult
from adr.verify.judge import Judge
from tests.test_decomposer_runtime import Session, _claim

JUDGED = ("judge", {"question": "Is it fixed?", "evidence": ["diff"]})
DECIDED = ("decide", {"question": "Does the change mark it done?", "evidence": ["diff"]})


class UnpricedJudgeModel:
    """A judge call that succeeds with a real answer, but whose served model isn't
    in PRICES_PER_MTOK: cost_usd comes back None, same as a real unpriced model."""

    name = "openai:unpriced-model"

    def generate(self, **kw: object) -> ModelResult:
        data = {"choice": "supported", "probability": 0.9, "reason": "fixed", "evidence_hashes": []}
        return ModelResult(data, "unpriced-model", 5, 10, 5, None)


class FakeT2:
    name = "fake:t2"

    def __init__(self) -> None:
        self.calls = 0

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        self.calls += 1
        p = 0.95 if packet.claim_kind == "relevance" else 0.9
        return Decision("supported", p, 5, 0.0001, "fake-t2")  # type: ignore[arg-type]


class TwoClaimSession(Session):
    def __init__(self, runtime: Runtime, tmp_path: Path, t2: FakeT2) -> None:
        from adr.verify.gateway import FakeModel

        # The judge claim comes first, so it settles (and would poison the run)
        # before the decide claim's T2 check is ever attempted.
        self.rt = Runtime(
            runtime.store,
            runtime.artifacts,
            {"claude_code": "gate"},
            decomposer_model=FakeModel(
                {
                    "claims": [
                        _claim("judged", [JUDGED], text="A judge-only claim."),
                        _claim("decided", [DECIDED], text="A decide-only claim."),
                    ]
                }
            ),
            decision_model=t2,
            judge=Judge(UnpricedJudgeModel()),
            cost_cap_usd=1.0,
            claims_in_background=False,
        )
        self.workdir = tmp_path


def test_an_unpriced_judge_call_does_not_disable_a_later_t2_check(
    runtime: Runtime, tmp_path: Path
) -> None:
    t2 = FakeT2()
    s = TwoClaimSession(runtime, tmp_path, t2)
    s.start()
    s.prove_template_claims()
    s.stop()

    run = s.rt._runs["s"]
    # The judge's own successful-but-unpriced call is flagged, informationally,
    # without blocking anything after it.
    assert run.cost_unpriced is True
    assert run.cost_unknown is False
    assert run.paid_calls_allowed is True

    checks = {c["tier"]: c for c in s.rt.store.checks_for_run("s") if c["tier"] in ("T2", "T3")}
    assert "T3" in checks and checks["T3"]["cost_usd"] == 0.0  # used, not counted
    # This is the bug as it showed up live: without the fix, the decide claim's
    # T2 check never runs at all once the judge call ahead of it sets cost_unknown.
    assert "T2" in checks, "the T2 check after the unpriced judge call never ran"
    assert t2.calls >= 1

    # Neither model is calibrated, so both verdicts are advice only (uncertain),
    # but the point is that both ran: the judge's unpriced success used its answer
    # and let T2 run right after it in the same settle.
    claims = {c["claim_id"]: json.loads(c["claim_json"]) for c in s.rt.store.latest_claims("s")}
    assert claims["s/d/judged"]["status"] == "uncertain"
    assert claims["s/d/decided"]["status"] == "uncertain"
