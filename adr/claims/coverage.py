"""Coverage check: every request part should be covered by at least one claim.

The decomposer splits the request into parts (adr/claims/decomposer.py) and links each
claim to the part(s) it covers. A part no claim covers is a hole in the plan — the kind
of dropped or narrowed requirement ADR otherwise can't see, since the agent is then the
only thing that would notice. Each uncovered part becomes a ``coverage`` claim with a
decision-model check asking whether the work shows that part is done. Its own claim kind
keeps its calibration and threshold apart from every other kind, so, like any model-only
claim, it advises until that check is calibrated on coverage claims, then gates at the
stop (adr/runtime.py _advisory_only). Models never run before an action, so it never
holds one.

See docs/09-needs-in-adr.md.
"""

from __future__ import annotations

from adr.core.claims import Claim, RequestPart
from adr.core.verdict import CheckSpec

# A coverage claim's template key is "<task type>/coverage/uncovered", the same
# "<task type>/<kind>/<template>" shape as every other claim.
TEMPLATE = "coverage/uncovered"
_EVIDENCE = ("request", "agent_message", "diff")  # selectors the decide check reads


def covered_part_ids(claims: list[Claim]) -> set[str]:
    """The ids of every part some claim covers."""
    return {pid for c in claims for pid in c.covers}


def uncovered(parts: list[RequestPart], claims: list[Claim]) -> list[RequestPart]:
    """Parts that no claim covers, in the order given."""
    covered = covered_part_ids(claims)
    return [p for p in parts if p.id not in covered]


def coverage_claims(
    run_id: str,
    task_type: str,
    parts: list[RequestPart],
    claims: list[Claim],
    required: bool = True,
) -> list[Claim]:
    """A ``coverage`` claim for each uncovered part, with a ``decide`` check asking
    whether the work shows that part is done. Being model-only, a required one advises
    until the check is calibrated on coverage claims, then gates at the stop. The runtime
    passes required=False when no decision model is configured, since nothing could
    settle it then.
    """
    made = []
    for p in uncovered(parts, claims):
        question = f"Does the agent's work show this part of the request is done: {p.text}?"
        made.append(
            Claim(
                id=f"{run_id}/uncovered/{p.id}",
                run_id=run_id,
                text=f"The request asks for: {p.text}",
                kind="coverage",
                source="request",
                required=required,
                risk="medium",
                template_key=f"{task_type}/{TEMPLATE}",
                covers=[p.id],
                check_plan=[
                    CheckSpec(
                        kind="decide",
                        params={"question": question, "evidence": list(_EVIDENCE)},
                        description=f"Show this part of the request is done: {p.text}",
                    )
                ],
            )
        )
    return made
