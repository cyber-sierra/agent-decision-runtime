"""Settle each claim at the cheapest tier that can.

A claim's check plan is ordered cheapest first. The router evaluates each check
through the catalog and stops at the first that comes back supported or refuted.
Checks that stay uncertain and only the agent can run (``ledger`` kinds) go back
to it as required checks. The model tiers (T2 decision model, T3 judge) come in
M2 and slot in after the deterministic checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from adr.core.claims import Claim, ClaimStatus, EvidenceRef, VerifierInfo
from adr.core.verdict import CheckSpec
from adr.verify.catalog import CATALOG, CheckContext, evaluate

DETERMINISTIC_VERSION = "det-2"


@dataclass
class Settlement:
    status: ClaimStatus
    reason: str
    evidence: list[EvidenceRef]
    verifier: VerifierInfo
    required_checks: list[CheckSpec] = field(default_factory=list)


def settle(claim: Claim, ctx: CheckContext, ledger_only: bool = False) -> Settlement:
    """Evaluate the claim's checks in order.

    ``ledger_only`` skips checks ADR would run itself, for cheap re-settling after
    every tool result; the full plan runs at pre-completion.
    """
    first_uncertain: tuple[str, VerifierInfo] | None = None
    required: list[CheckSpec] = []
    for spec in claim.check_plan:
        kind = CATALOG[spec.kind]
        if ledger_only and kind.runs != "ledger":
            continue
        result = evaluate(spec, ctx)
        verifier = VerifierInfo(
            method="ledger" if kind.runs == "ledger" else "deterministic",
            model=spec.kind,
            version=DETERMINISTIC_VERSION,
        )
        if result.status in ("supported", "refuted"):
            return Settlement(result.status, result.reason, result.evidence, verifier)
        if first_uncertain is None:
            first_uncertain = (result.reason, verifier)
        if kind.runs == "ledger":
            required.append(spec)
    if first_uncertain is None:
        return Settlement("open", "Not checked yet.", [], VerifierInfo(method="none"), required)
    reason, verifier = first_uncertain
    return Settlement("uncertain", reason, [], verifier, required)
