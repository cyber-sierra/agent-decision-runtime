"""Whether an event is worth checking at all (design: "Checkpoints and the risk
gate").

v0 scores an action by hand-written weights from the policy: its side-effect
class, plus a penalty when it cannot be undone. The gate checks it when the
score reaches the policy threshold. Two rules override the score:

- Read-only actions are never checked.
- Once the run's budget is spent, only pre-completion is checked.

The design also weighs how many open claims depend on the action, so that a local
write unrelated to any claim gets checked. M1 claims carry no target paths, so
that term waits for claim links; until then the default threshold checks
external actions only.
"""

from __future__ import annotations

from dataclasses import dataclass

from adr.core.events import Checkpoint
from adr.core.session import RunState
from adr.gate.rules import Classification
from adr.policy.schema import GateRisk


@dataclass(frozen=True)
class Assessment:
    score: float
    check: bool
    reason: str  # why it is or isn't checked, for the record


def budget_allows(checkpoint: Checkpoint, run: RunState) -> bool:
    """Whether the gate still checks this checkpoint for the run."""
    return checkpoint == "pre_completion" or not run.budget_exhausted


def assess(cls: Classification, run: RunState, risk: GateRisk) -> Assessment:
    """Assess a proposed action (pre-action)."""
    score = risk.class_weight.get(cls.side_effect_class, 0.0)
    if not cls.reversible:
        score += risk.irreversible_weight
    score = round(score, 3)
    if cls.side_effect_class == "read_only":
        return Assessment(score, False, "read_only_never_checked")
    if not budget_allows("pre_action", run):
        return Assessment(score, False, "budget_exhausted")
    if score >= risk.check_threshold:
        return Assessment(score, True, f"score {score} >= {risk.check_threshold}")
    return Assessment(score, False, f"score {score} < {risk.check_threshold}")
