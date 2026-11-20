"""Coverage check: every request part should be covered by at least one claim.

The decomposer splits the request into parts (adr/claims/decomposer.py) and links each
claim to the part(s) it covers. A part no claim covers is a hole in the plan — the kind
of dropped or narrowed requirement ADR otherwise can't see, since the agent is then the
only thing that would notice. Each uncovered part becomes an advisory ``scope`` claim
naming what the request asked for, so the gap is surfaced (and, once trusted, gated).

See docs/09-needs-in-adr.md.
"""

from __future__ import annotations

from adr.core.claims import Claim, RequestPart

UNCOVERED_TEMPLATE_KEY = "request/scope/uncovered"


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
    required: bool = False,
) -> list[Claim]:
    """A ``scope`` claim for each uncovered part, naming what the request asked for. It
    carries no deterministic check: a later claim covering the part, or the agent showing
    the part is done, is what settles it. ``required`` is False by default so phase 1
    only advises; phase 2 passes True to gate once the false-flag rate is acceptable.
    """
    return [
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
        )
        for p in uncovered(parts, claims)
    ]
