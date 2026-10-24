"""Settle each claim at the cheapest tier that can.

M1 runs T0 only: evidence already in the ledger, through the deterministic rule
the policy names. When T0 leaves a claim unsettled, the next steps of its check
plan go back to the agent as required checks, since only the agent acts. T1
checks ADR runs itself, and the model tiers, come in later slices.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from adr.core.claims import Claim, ClaimStatus, EvidenceRef, VerifierInfo
from adr.core.verdict import CheckSpec
from adr.policy.schema import ClaimTemplate
from adr.verify.deterministic.ledger import Ledger
from adr.verify.deterministic.rules import RULES

T0_VERSION = "t0-1"


@dataclass
class Settlement:
    status: ClaimStatus
    reason: str
    evidence: list[EvidenceRef]
    verifier: VerifierInfo
    required_checks: list[CheckSpec] = field(default_factory=list)


def settle(claim: Claim, template: ClaimTemplate, ledger: Ledger) -> Settlement:
    result = RULES[template.rule](ledger)
    checks = []
    if result.status != "supported":
        checks = [
            CheckSpec(kind=step, description=template.do)
            for step in template.check_plan
            if step not in ("ledger", "judge")
        ]
    return Settlement(
        status=result.status,
        reason=result.reason,
        evidence=result.evidence,
        verifier=VerifierInfo(method="ledger", model=template.rule, version=T0_VERSION),
        required_checks=checks,
    )
