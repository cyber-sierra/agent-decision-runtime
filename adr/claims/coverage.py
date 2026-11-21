"""Coverage check: every request part should be covered by at least one claim.

The decomposer splits the request into parts (adr/claims/decomposer.py) and links each
claim to the part(s) it covers. A part no claim covers is a hole in the plan — the kind
of dropped or narrowed requirement ADR otherwise can't see, since the agent is then the
only thing that would notice. Each uncovered part becomes a ``scope`` claim with a
decision-model check asking whether the work shows that part is done — so, like any
model-only claim, it advises until the model is calibrated and gates after
(adr/runtime.py _advisory_only).

See docs/09-needs-in-adr.md.
"""

from __future__ import annotations

from adr.core.claims import Claim, RequestPart
from adr.core.verdict import CheckSpec

UNCOVERED_TEMPLATE_KEY = "request/scope/uncovered"
_EVIDENCE = ["request", "agent_message", "diff"]  # selectors the decide check reads


def covered_part_ids(claims: list[Claim]) -> set[str]:
    """The ids of every part some claim covers."""
    return {pid for c in claims for pid in c.covers}


def uncovered(parts: list[RequestPart], claims: list[Claim]) -> list[RequestPart]:
    """Parts that no claim covers, in the order given."""
    covered = covered_part_ids(claims)
    return [p for p in parts if p.id not in covered]


def coverage_claims(
    run_id: str,
    parts: list[RequestPart],
    claims: list[Claim],
    required: bool = True,
) -> list[Claim]:
    """A ``scope`` claim for each uncovered part, with a ``decide`` check asking whether
    the work shows that part is done. It is a model-only claim, so required=True is safe:
    it advises until the decision model is calibrated, then gates. Pass required=False to
    keep it advisory regardless.
    """
    made = []
    for p in uncovered(parts, claims):
        question = f"Does the agent's work show this part of the request is done: {p.text}?"
        made.append(
            Claim(
                id=f"{run_id}/uncovered/{p.id}",
                run_id=run_id,
                text=f"The request asks for: {p.text}",
                kind="scope",
                source="request",
                required=required,
                risk="medium",
                template_key=UNCOVERED_TEMPLATE_KEY,
                covers=[p.id],
                check_plan=[
                    CheckSpec(
                        kind="decide",
                        params={"question": question, "evidence": _EVIDENCE},
                        description=f"Show this part of the request is done: {p.text}",
                    )
                ],
            )
        )
    return made
