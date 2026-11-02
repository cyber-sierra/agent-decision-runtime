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
from adr.verify.judge import PROMPT_VERSION as JUDGE_PROMPT_VERSION
from adr.verify.judge import Judge

DETERMINISTIC_VERSION = "det-2"
# (model name, prompt version, claim kind, raw score) -> (calibrated probability,
# may settle supported, may settle refuted), or None when there is no current
# calibration for that model and kind. Each direction has its own precision bar.
Calibrate = Callable[[str, str, str, float], tuple[float, bool, bool] | None]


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
    calibrated: float | None = None  # the probability the router judged by
    choice: str = ""  # the model's own answer, before calibration
    said: str = ""  # the judge's reason, kept apart from the verdict (T2 gives none)
    cited: list[str] = field(default_factory=list)  # labels of the evidence it relied on


@dataclass
class ModelTiers:
    decision: DecisionModel | None = None
    judge: Judge | None = None
    thresholds: dict[str, tuple[float, float]] = field(default_factory=dict)  # kind -> (sup, ref)
    calibrate: Calibrate | None = None
    budget_allows: Callable[[], bool] = lambda: True
    spend: Callable[[float | None], None] = lambda cost: None
    spend_unpriced: Callable[[], None] = lambda: None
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
    claim_kind: str,
    calibrated: tuple[float, bool, bool] | None,
    thresholds: dict[str, tuple[float, float]],
) -> ClaimStatus:
    if calibrated is None or claim_kind not in thresholds:
        return "uncertain"
    p, may_support, may_refute = calibrated
    supported, refuted = thresholds[claim_kind]
    if p >= supported and may_support:
        return "supported"
    if 1 - p >= refuted and may_refute:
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
    # A decision model without its own version (a test double) gets the fallback's.
    version = (
        JUDGE_PROMPT_VERSION if is_judge else getattr(model, "prompt_version", T2_PROMPT_VERSION)
    )
    verifier = VerifierInfo(
        method="judge" if is_judge else "decision_model", model=model.name, version=version
    )
    try:
        if isinstance(model, Judge):
            v = model.judge(packet, tiers.judge_timeout_s)
            choice, score, said, cited = v.choice, v.score, v.reason, v.cited
            latency, cost = v.latency_ms, v.cost_usd
        else:
            d = model.decide(packet, tiers.decision_timeout_s)
            choice, score, said, cited = d.choice, d.score, "", []
            latency, cost = d.latency_ms, d.cost_usd
    except Exception as exc:  # noqa: BLE001 - a bad reply must not take the settlement down
        billed = getattr(exc, "maybe_billed", False)
        if billed:
            tiers.spend(None)  # a timeout may still be billed: stop further paid calls
        reason = f"{tier} failed: {exc}"
        cost = None if billed else 0.0
        return ModelCall(tier, verifier, "uncertain", reason, None, packet_hash, 0, cost), reason
    # A successful call ADR can't price (the model isn't in PRICES_PER_MTOK) is not
    # billing-uncertain: use it normally, just don't count it toward the cap.
    if cost is None:
        tiers.spend_unpriced()
        cost = 0.0
    else:
        tiers.spend(cost)
    calibrated = (
        tiers.calibrate(model.name, version, claim.kind, score) if tiers.calibrate else None
    )
    status = _status(claim.kind, calibrated, tiers.thresholds)
    if status != choice:
        status = "uncertain"  # the model's own choice and its probability must agree
    shown = f"{score:.2f}" if calibrated is None else f"{calibrated[0]:.2f} calibrated"
    # The judge's own words stay out of the verdict's reason: they reach the agent
    # only as labelled advice, and only with citations (the runtime's diagnosis).
    reason = f"{tier} says {choice} (p={shown})."
    if status == "uncertain" and choice != "uncertain":
        if calibrated is None:
            reason += " Not yet calibrated, so this is advice only."
        elif claim.kind not in tiers.thresholds:
            reason += f" The policy sets no threshold for {claim.kind} claims, so this is advice."
        else:
            reason += " Not enough to settle the claim at its calibrated precision."
    p = calibrated[0] if calibrated else None
    labels = {item.hash: item.label for item in packet.items}
    call = ModelCall(
        tier,
        verifier,
        status,
        reason,
        score,
        packet_hash,
        latency,
        cost,
        p,
        choice,
        said,
        [labels[h] for h in cited if h in labels],
    )
    return call, reason


def _all_checks(claim: Claim, ctx: CheckContext, ledger_only: bool) -> Settlement | None:
    """A claim whose checks must all hold (``combine: all``): one refuted check
    refutes it, and it is supported only when every ledger and ADR check supports it.
    Without this the first decisive check settled the claim and the rest, such as
    "and nothing else", never ran. Model checks stay a fallback in settle(): they
    advise until calibrated, so they don't hold a deterministic claim back. Returns
    None when this doesn't decide the claim."""
    kinds = [(s, CATALOG[s.kind]) for s in claim.check_plan if CATALOG[s.kind].runs != "model"]
    # In the ledger-only pass the ADR checks don't run, so it can refute but not support.
    skipped = ledger_only and any(k.runs != "ledger" for _, k in kinds)
    if ledger_only:
        kinds = [(s, k) for s, k in kinds if k.runs == "ledger"]
    if len(kinds) < 2 and not (skipped and kinds):
        return None  # one check: nothing to combine
    evidence: list[EvidenceRef] = []
    reasons: list[str] = []
    verifier = VerifierInfo(method="none")
    for spec, kind in kinds:
        result = evaluate(spec, ctx)
        info = VerifierInfo(
            method="ledger" if kind.runs == "ledger" else "deterministic",
            model=spec.kind,
            version=DETERMINISTIC_VERSION,
        )
        if result.status == "refuted":
            return Settlement("refuted", result.reason, result.evidence, info)
        if result.status == "waived":
            continue  # the check says it doesn't apply here: it neither holds nor blocks
        if result.status != "supported":
            return None  # settle() reports the first uncertain check and what it needs
        verifier = info
        evidence += result.evidence
        reasons.append(result.reason)
    if skipped:
        return None
    if not reasons:  # every check said it doesn't apply
        return Settlement("waived", "No check applies here.", [], verifier)
    return Settlement("supported", " ".join(reasons), evidence, verifier)


def _model_veto(claim: Claim, ctx: CheckContext, tiers: ModelTiers, held: Settlement) -> Settlement:
    """Deterministic checks all support a ``combine: all`` claim, but a model check in
    its plan can still refute it: only a calibrated tier returns a refutation, so an
    uncalibrated one advises and never overturns what the checks showed."""
    calls: list[ModelCall] = []
    for spec in (s for s in claim.check_plan if CATALOG[s.kind].runs == "model"):
        call, reason = _run_model(claim, spec, ctx, tiers)
        if call is None:
            continue
        calls.append(call)
        if call.status == "refuted":
            ref = EvidenceRef(
                artifact_hash=call.packet_hash,
                kind="evidence_packet",
                stance="refutes",
                note=f"{call.tier} verdict",
            )
            return Settlement(
                "refuted",
                reason,
                [ref],
                call.verifier,
                confidence=call.calibrated,
                model_calls=calls,
            )
    held.model_calls = calls
    return held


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
    if claim.combine == "all" and (conjunction := _all_checks(claim, ctx, ledger_only)):
        if conjunction.status == "supported" and tiers is not None and not ledger_only:
            return _model_veto(claim, ctx, tiers, conjunction)
        return conjunction
    # Two or more deterministic checks that must all hold: below, only a refutation
    # settles the claim. A check that holds can't speak for the ones still uncertain.
    conjunctive = (
        claim.combine == "all"
        and sum(CATALOG[s.kind].runs != "model" for s in claim.check_plan) >= 2
    )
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
                    confidence=call.calibrated,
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
        # waived: the check's own rule says it doesn't apply here (no git history).
        if result.status == "refuted" or (
            result.status in ("supported", "waived") and not conjunctive
        ):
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
