"""Bounded intervention (principle 6): ADR must never trap an agent.

- At most N consecutive blocks on the same claim, then downgrade to advise.
- A repeat block on a claim with no new evidence is a loop: escalate to a person
  where the checkpoint can ask one, otherwise allow and leave the claim uncertain.
- A per-run cap on total blocks.
- Read-only actions are never blocked.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from adr.core.events import Capability, DecisionEvent
from adr.core.session import RunState
from adr.core.verdict import Decision
from adr.policy.schema import Guardrails


@dataclass
class GuardrailOutcome:
    decision: Decision
    hits: list[str] = field(default_factory=list)


def apply(
    proposed: Decision,
    claim_id: str | None,
    event: DecisionEvent,
    run: RunState,
    evidence_key: str,
    level: Capability,
    limits: Guardrails,
) -> GuardrailOutcome:
    """Bound a proposed decision and update the run's block counters.

    ``evidence_key`` identifies the evidence behind the claim now (the ledger
    position and the hashes the checks produced); ``level`` is the effective level
    at this checkpoint, which decides whether a loop can go to a person.
    """
    if proposed not in ("block", "ask_human"):
        return GuardrailOutcome(proposed)
    if event.action is not None and event.action.side_effect_class == "read_only":
        return GuardrailOutcome("allow", ["read_only_never_blocked"])
    if claim_id is None:
        return GuardrailOutcome(proposed)

    if run.last_block_evidence.get(claim_id) == evidence_key:
        if level == "ask_human":
            return GuardrailOutcome("ask_human", ["loop_no_new_evidence:ask_human"])
        return GuardrailOutcome("allow", ["loop_no_new_evidence:allow_uncertain"])
    if run.consecutive_blocks.get(claim_id, 0) >= limits.max_consecutive_blocks_per_claim:
        return GuardrailOutcome("advise", ["max_consecutive_blocks_per_claim"])
    if run.blocks_total >= limits.max_blocks_per_run:
        return GuardrailOutcome("advise", ["max_blocks_per_run"])

    run.consecutive_blocks[claim_id] = run.consecutive_blocks.get(claim_id, 0) + 1
    run.blocks_total += 1
    run.last_block_evidence[claim_id] = evidence_key
    return GuardrailOutcome(proposed)


def clear(run: RunState, claim_id: str) -> None:
    """A claim stopped being blocked (it was settled), so its streak ends."""
    run.consecutive_blocks.pop(claim_id, None)
    run.last_block_evidence.pop(claim_id, None)
