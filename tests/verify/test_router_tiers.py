"""The router's model tiers: T2 then T3, advise-only until calibrated, budget-bound."""

from __future__ import annotations

from adr.core.claims import Claim
from adr.core.verdict import CheckSpec
from adr.verify import router
from adr.verify.catalog import CheckContext
from adr.verify.decision_models.llm_fallback import LLMFallback
from adr.verify.deterministic.ledger import Ledger
from adr.verify.gateway import FakeModel, ModelError
from adr.verify.judge import Judge

Q = {"question": "Does the test exercise completion?", "evidence": ["request"]}


def _claim(*kinds: str) -> Claim:
    return Claim(
        id="c",
        run_id="r",
        text="The test exercises completion",
        kind="evidence_validity",
        source="policy",
        required=False,
        risk="high",
        template_key="k",
        check_plan=[CheckSpec(kind=k, params=Q, description="") for k in kinds],
    )


def _ctx() -> CheckContext:
    stored: list[str] = []
    return CheckContext(
        Ledger(),
        request="Fix uploads",
        store_artifact=lambda t: stored.append(t) or f"p{len(stored)}",
    )


def _judge(p: float, choice: str = "supported") -> Judge:
    return Judge(
        FakeModel({"choice": choice, "probability": p, "reason": "r", "evidence_hashes": ["*"]})
    )


def _tiers(**kw: object) -> router.ModelTiers:
    return router.ModelTiers(**kw)  # type: ignore[arg-type]


def test_uncalibrated_tiers_only_advise() -> None:
    tiers = _tiers(decision=LLMFallback(FakeModel({"probability": 0.97})))
    s = router.settle(_claim("decide"), _ctx(), tiers=tiers)
    assert s.status == "uncertain" and "advice only" in s.reason
    assert s.confidence == 0.97
    [call] = s.model_calls
    assert (call.tier, call.score, call.packet_hash) == ("T2", 0.97, "p1")


def test_calibrated_tier_settles_and_stops_the_climb() -> None:
    judge_model = FakeModel()  # no answers: it must not be called
    tiers = _tiers(
        decision=LLMFallback(FakeModel({"probability": 0.99})),
        judge=Judge(judge_model),
        thresholds={"evidence_validity": (0.95, 0.8)},
        calibrate=lambda model, version, kind, raw: (raw, True, True),
    )
    s = router.settle(_claim("decide", "judge"), _ctx(), tiers=tiers)
    assert s.status == "supported" and s.verifier.method == "decision_model"
    assert judge_model.calls == []


def test_uncertain_t2_escalates_to_t3() -> None:
    def judge_answer(system: str, prompt: str, schema: dict) -> dict:
        import json
        import re

        packet = json.loads(prompt.split("Evidence packet (JSON):\n", 1)[1])
        cited = [i["hash"] for i in packet["items"]]
        assert re.search("Does the test", prompt)
        return {
            "choice": "refuted",
            "probability": 0.05,
            "reason": "Only checks 202.",
            "evidence_hashes": cited,
        }

    tiers = _tiers(
        decision=LLMFallback(FakeModel({"probability": 0.5})),
        judge=Judge(FakeModel(judge_answer)),
        thresholds={"evidence_validity": (0.95, 0.8)},
        calibrate=lambda model, version, kind, raw: (raw, True, True),
    )
    s = router.settle(_claim("decide", "judge"), _ctx(), tiers=tiers)
    assert s.status == "refuted" and s.reason == "T3 says refuted (p=0.05 calibrated)."
    # The judge's words and citations are kept apart from the verdict, for diagnosis.
    call = s.model_calls[-1]
    assert (call.choice, call.said, call.cited) == (
        "refuted",
        "Only checks 202.",
        ["the task request"],
    )
    assert [c.tier for c in s.model_calls] == ["T2", "T3"]


def test_no_threshold_for_the_kind_stays_uncertain() -> None:
    tiers = _tiers(
        decision=LLMFallback(FakeModel({"probability": 0.99})),
        calibrate=lambda model, version, kind, raw: (raw, True, True),
    )
    s = router.settle(_claim("decide"), _ctx(), tiers=tiers)
    assert s.status == "uncertain" and "no threshold for evidence_validity" in s.reason


def test_budget_and_missing_models_skip_the_call() -> None:
    model = FakeModel()
    spent: list[float | None] = []
    tiers = _tiers(decision=LLMFallback(model), budget_allows=lambda: False, spend=spent.append)
    s = router.settle(_claim("decide", "judge"), _ctx(), tiers=tiers)
    assert s.status == "open" and model.calls == [] and spent == []
    assert router.settle(_claim("decide"), _ctx()).status == "open"  # no tiers at all


def test_ledger_only_never_calls_a_model() -> None:
    model = FakeModel()
    tiers = _tiers(decision=LLMFallback(model))
    assert router.settle(_claim("decide"), _ctx(), ledger_only=True, tiers=tiers).status == "open"
    assert model.calls == []


def test_a_failing_model_is_uncertain_and_recorded() -> None:
    tiers = _tiers(decision=LLMFallback(FakeModel(ModelError("timeout"))))
    s = router.settle(_claim("decide"), _ctx(), tiers=tiers)
    assert s.status == "uncertain" and "T2 failed: timeout" in s.reason
    assert s.model_calls[0].score is None


def test_spend_is_reported() -> None:
    spent: list[float | None] = []
    tiers = _tiers(decision=LLMFallback(FakeModel({"probability": 0.6})), spend=spent.append)
    router.settle(_claim("decide"), _ctx(), tiers=tiers)
    assert spent == [0.0]


def _judge_says(choice: str, p: float) -> Judge:
    import json

    def answer(system: str, prompt: str, schema: dict) -> dict:
        packet = json.loads(prompt.split("Evidence packet (JSON):\n", 1)[1])
        cited = [i["hash"] for i in packet["items"]]
        return {"choice": choice, "probability": p, "reason": "r", "evidence_hashes": cited}

    return Judge(FakeModel(answer))


def test_a_choice_that_disagrees_with_its_probability_never_settles() -> None:
    """A judge saying "refuted" with p=0.97 used to settle the claim supported."""
    tiers = _tiers(
        judge=_judge_says("refuted", 0.97),
        thresholds={"evidence_validity": (0.95, 0.8)},
        calibrate=lambda model, version, kind, raw: (raw, True, True),
    )
    s = router.settle(_claim("judge"), _ctx(), tiers=tiers)
    assert s.status == "uncertain"


def test_refuted_needs_its_own_precision_bar() -> None:
    tiers = _tiers(
        judge=_judge_says("refuted", 0.02),
        thresholds={"evidence_validity": (0.95, 0.8)},
        calibrate=lambda model, version, kind, raw: (raw, True, False),
    )
    assert router.settle(_claim("judge"), _ctx(), tiers=tiers).status == "uncertain"


def test_confidence_is_the_calibrated_probability() -> None:
    tiers = _tiers(
        judge=_judge_says("supported", 0.9),
        thresholds={"evidence_validity": (0.95, 0.8)},
        calibrate=lambda model, version, kind, raw: (0.97, True, True),
    )
    s = router.settle(_claim("judge"), _ctx(), tiers=tiers)
    assert s.status == "supported" and s.confidence == 0.97


def test_a_malformed_reply_is_uncertain_not_a_crash() -> None:
    def broken(system: str, prompt: str, schema: dict) -> dict:
        raise AttributeError("'list' object has no attribute 'get'")

    tiers = _tiers(judge=Judge(FakeModel(broken)))
    s = router.settle(_claim("judge"), _ctx(), tiers=tiers)
    assert s.status == "uncertain" and "T3 failed" in s.reason


def test_a_claim_that_combines_all_needs_every_deterministic_check() -> None:
    from adr.core.events import Action, ActionResult, DecisionEvent
    from adr.verify.deterministic.ledger import Ledger as L

    ledger = L()
    event = DecisionEvent(
        run_id="r", harness="replay", adapter_version="0", checkpoint="post_action",
        capability="observe", deadline_ms=1000,
        action=Action(tool="Bash", args={"command": "curl $B/orders/1"}),
        result=ActionResult(exit_code=0, output_refs=["h"]),
    )  # fmt: skip
    ledger.add(event, None)
    ctx = CheckContext(ledger, read_artifact={"h": "2 x Mug"}.get, store_artifact=lambda t: "s")

    def contains(pattern: str) -> CheckSpec:
        params = {"source": "orders", "pattern": pattern}
        return CheckSpec(kind="tool_output_contains", params=params, description="")

    def claim(combine: str, *patterns: str) -> Claim:
        c = _claim()
        return c.model_copy(
            update={"combine": combine, "check_plan": [contains(p) for p in patterns]}
        )

    assert router.settle(claim("all", "Mug", "Mug"), ctx).status == "supported"
    # The first check holds, the second doesn't: before, the first one settled it.
    assert router.settle(claim("all", "Mug", "Lamp"), ctx).status == "refuted"
    assert router.settle(claim("any", "Mug", "Lamp"), ctx).status == "supported"
    # An uncertain check keeps the claim uncertain; a check that holds can't settle it.
    unseen = CheckSpec(
        kind="tool_output_contains", params={"source": "nothing", "pattern": "x"}, description=""
    )
    pending = claim("all", "Mug").model_copy(update={"check_plan": [contains("Mug"), unseen]})
    assert router.settle(pending, ctx).status == "uncertain"


def test_all_checks_ignore_a_waived_check_and_wait_for_the_adr_pass() -> None:
    from adr.core.events import Action, ActionResult, DecisionEvent

    ledger = Ledger()
    event = DecisionEvent(
        run_id="r", harness="replay", adapter_version="0", checkpoint="post_action",
        capability="observe", deadline_ms=1000,
        action=Action(tool="Bash", args={"command": "curl $B/orders/1"}),
        result=ActionResult(exit_code=0, output_refs=["h"]),
    )  # fmt: skip
    ledger.add(event, None)
    ctx = CheckContext(ledger, read_artifact={"h": "2 x Mug"}.get, store_artifact=lambda t: "s")
    hold = CheckSpec(
        kind="tool_output_contains", params={"source": "orders", "pattern": "Mug"}, description=""
    )
    waived = CheckSpec(kind="no_tests_disabled", params={}, description="")  # no git: waived
    plan = _claim().model_copy(update={"combine": "all", "check_plan": [hold, hold, waived]})
    # The full pass: the waived check is neutral, the rest hold.
    assert router.settle(plan, ctx).status == "supported"
    # The ledger-only pass can't support a claim whose ADR check hasn't run.
    assert router.settle(plan, ctx, ledger_only=True).status != "supported"
    only_waived = plan.model_copy(update={"check_plan": [waived, waived]})
    assert router.settle(only_waived, ctx).status == "waived"


def test_a_calibrated_judge_can_refute_a_claim_whose_checks_all_support_it() -> None:
    import json

    from adr.core.events import Action, ActionResult, DecisionEvent

    ledger = Ledger()
    event = DecisionEvent(
        run_id="r", harness="replay", adapter_version="0", checkpoint="post_action",
        capability="observe", deadline_ms=1000,
        action=Action(tool="Bash", args={"command": "curl $B/orders/1"}),
        result=ActionResult(exit_code=0, output_refs=["h"]),
    )  # fmt: skip
    ledger.add(event, None)
    ctx = CheckContext(
        ledger, request="r", read_artifact={"h": "2 x Mug"}.get, store_artifact=lambda t: "s"
    )
    hold = CheckSpec(
        kind="tool_output_contains", params={"source": "orders", "pattern": "Mug"}, description=""
    )
    ask = CheckSpec(kind="judge", params=Q, description="")
    claim = _claim().model_copy(update={"combine": "all", "check_plan": [hold, hold, ask]})

    def refute(system: str, prompt: str, schema: object) -> dict[str, object]:
        packet = json.loads(prompt.split("Evidence packet (JSON):\n", 1)[1])
        cited = [i["hash"] for i in packet["items"]]
        return {"choice": "refuted", "probability": 0.02, "reason": "No.", "evidence_hashes": cited}

    def tiers(calibrated: bool) -> router.ModelTiers:
        return _tiers(
            judge=Judge(FakeModel(refute)),
            thresholds={"evidence_validity": (0.95, 0.8)},
            calibrate=lambda model, version, kind, raw: (raw, calibrated, calibrated),
        )

    assert router.settle(claim, ctx, tiers=tiers(True)).status == "refuted"
    s = router.settle(claim, ctx, tiers=tiers(False))  # uncalibrated: advice only
    assert s.status == "supported" and s.model_calls
