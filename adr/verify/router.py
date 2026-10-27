"""Settle each claim at the cheapest tier that can.

A claim's check plan is ordered cheapest first, so the router climbs T0 (the
ledger) and T1 (checks ADR runs) before T2 (a decision model) and T3 (the
judge), and stops at the first check that comes back supported or refuted.
Checks that stay uncertain and only the agent can run (``ledger`` kinds) go back
to it as required checks.

Model tiers run only in a full settlement (pre-completion), only when the tier
is configured and the run's budget allows a paid call, and they settle a claim
only with a current calibration and a threshold for the claim's kind. Without
both, their answer is recorded and shown, and the claim stays uncertain: advise
only, as the design requires until calibration exists.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from adr.core.claims import Claim, ClaimStatus, EvidenceRef, VerifierInfo
from adr.core.verdict import CheckSpec
from adr.verify.catalog import CATALOG, CheckContext, ModelCheckParams, evaluate
from adr.verify.decision_models import DecisionModel
from adr.verify.decision_models.llm_fallback import PROMPT_VERSION as T2_PROMPT_VERSION
from adr.verify.evidence import EvidenceSource, Packet, build_packet
from adr.verify.gateway import ModelError
from adr.verify.judge import PROMPT_VERSION as JUDGE_PROMPT_VERSION
from adr.verify.judge import Judge

DETERMINISTIC_VERSION = "det-2"
# (model name, prompt version, claim kind, raw score) -> calibrated probability,
# or None when there is no current calibration for that model and kind.
Calibrate = Callable[[str, str, str, float], float | None]


@dataclass
class ModelCall:
    """One paid call to a model tier, recorded as its own check."""

    tier: str  # "T2" or "T3"
    verifier: VerifierInfo
    status: ClaimStatus
    reason: str
    score: float | None
    packet_hash: str
    latency_ms: int
    cost_usd: float | None


@dataclass
class ModelTiers:
    decision: DecisionModel | None = None
    judge: Judge | None = None
    thresholds: dict[str, tuple[float, float]] = field(default_factory=dict)  # kind -> (sup, ref)
    calibrate: Calibrate | None = None
    budget_allows: Callable[[], bool] = lambda: True
    spend: Callable[[float | None], None] = lambda cost: None
    decision_timeout_s: float = 2.0
    judge_timeout_s: float = 30.0


@dataclass
class Settlement:
    status: ClaimStatus
    reason: str
    evidence: list[EvidenceRef]
    verifier: VerifierInfo
    required_checks: list[CheckSpec] = field(default_factory=list)
    confidence: float | None = None
    model_calls: list[ModelCall] = field(default_factory=list)


def _status(
    claim_kind: str, p: float | None, thresholds: dict[str, tuple[float, float]]
) -> ClaimStatus:
    if p is None or claim_kind not in thresholds:
        return "uncertain"
    supported, refuted = thresholds[claim_kind]
    if p >= supported:
        return "supported"
    if 1 - p >= refuted:
        return "refuted"
    return "uncertain"


def _run_model(
    claim: Claim, spec: CheckSpec, ctx: CheckContext, tiers: ModelTiers
) -> tuple[ModelCall | None, str]:
    """Run one model check. Returns the call (None when nothing ran) and a reason."""
    is_judge = spec.kind == "judge"
    model = tiers.judge if is_judge else tiers.decision
    tier = "T3" if is_judge else "T2"
    if model is None:
        return None, f"No {tier} model is configured."
    if not tiers.budget_allows():
        return None, f"The run's cost cap is reached, so {tier} did not run."
    params = ModelCheckParams.model_validate(spec.params)
    source = EvidenceSource(
        ledger=ctx.ledger,
        workdir=ctx.workdir,
        request=ctx.request,
        agent_message=ctx.agent_message,
        read_artifact=ctx.read_artifact,
    )
    packet: Packet = build_packet(claim.text, claim.kind, params.question, params.evidence, source)
    packet_hash = ctx.artifact(packet.to_json())
    version = JUDGE_PROMPT_VERSION if is_judge else T2_PROMPT_VERSION
    verifier = VerifierInfo(
        method="judge" if is_judge else "decision_model", model=model.name, version=version
    )
    try:
        if isinstance(model, Judge):
            v = model.judge(packet, tiers.judge_timeout_s)
            choice, score, said = v.choice, v.score, v.reason
            latency, cost = v.latency_ms, v.cost_usd
        else:
            d = model.decide(packet, tiers.decision_timeout_s)
            choice, score, said = d.choice, d.score, ""
            latency, cost = d.latency_ms, d.cost_usd
    except ModelError as exc:
        reason = f"{tier} failed: {exc}"
        return ModelCall(tier, verifier, "uncertain", reason, None, packet_hash, 0, None), reason
    tiers.spend(cost)
    calibrated = (
        tiers.calibrate(model.name, version, claim.kind, score) if tiers.calibrate else None
    )
    status = (
        _status(claim.kind, calibrated, tiers.thresholds) if choice != "uncertain" else "uncertain"
    )
    shown = f"{score:.2f}" if calibrated is None else f"{calibrated:.2f} calibrated"
    reason = f"{tier} says {choice} (p={shown})" + (f": {said}" if said else ".")
    if status == "uncertain" and choice != "uncertain":
        reason += (
            " Not yet calibrated, so this is advice only."
            if calibrated is None
            else " Below the threshold to settle the claim."
        )
    return ModelCall(tier, verifier, status, reason, score, packet_hash, latency, cost), reason


def settle(
    claim: Claim,
    ctx: CheckContext,
    ledger_only: bool = False,
    tiers: ModelTiers | None = None,
) -> Settlement:
    """Evaluate the claim's checks in order.

    ``ledger_only`` skips checks ADR would run itself, for cheap re-settling after
    every tool result; the full plan, model tiers included, runs at pre-completion.
    """
    first_uncertain: tuple[str, VerifierInfo, float | None] | None = None
    required: list[CheckSpec] = []
    calls: list[ModelCall] = []
    for spec in claim.check_plan:
        kind = CATALOG[spec.kind]
        if ledger_only and kind.runs != "ledger":
            continue
        if kind.runs == "model":
            if tiers is None:
                continue
            call, reason = _run_model(claim, spec, ctx, tiers)
            if call is None:
                continue
            calls.append(call)
            if call.status in ("supported", "refuted"):
                ref = EvidenceRef(
                    artifact_hash=call.packet_hash,
                    kind="evidence_packet",
                    stance="supports" if call.status == "supported" else "refutes",
                    note=f"{call.tier} verdict",
                )
                return Settlement(
                    call.status,
                    reason,
                    [ref],
                    call.verifier,
                    confidence=call.score,
                    model_calls=calls,
                )
            if first_uncertain is None:
                first_uncertain = (reason, call.verifier, call.score)
            continue
        result = evaluate(spec, ctx)
        verifier = VerifierInfo(
            method="ledger" if kind.runs == "ledger" else "deterministic",
            model=spec.kind,
            version=DETERMINISTIC_VERSION,
        )
        if result.status in ("supported", "refuted"):
            return Settlement(
                result.status, result.reason, result.evidence, verifier, model_calls=calls
            )
        if first_uncertain is None:
            first_uncertain = (result.reason, verifier, None)
        if kind.runs == "ledger":
            required.append(spec)
    if first_uncertain is None:
        return Settlement(
            "open", "Not checked yet.", [], VerifierInfo(method="none"), required, model_calls=calls
        )
    # The cheapest tier's reason: for a ledger check it is what the agent can act on.
    reason, verifier, score = first_uncertain
    return Settlement("uncertain", reason, [], verifier, required, score, calls)
