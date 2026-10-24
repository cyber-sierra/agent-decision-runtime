"""Declared capability (design principle 7).

The effective level is the lower of what the harness supports and what the user
chose. Every verdict is downgraded to that level before it leaves the runtime.
"""

from __future__ import annotations

from adr.core.events import Capability
from adr.core.verdict import Decision, Verdict

_LEVEL_ORDER: dict[Capability, int] = {"observe": 0, "advise": 1, "gate": 2, "ask_human": 3}

# The strongest decision each level can deliver to the agent.
_DECISION_FOR_LEVEL: dict[Capability, dict[Decision, Decision]] = {
    "observe": {"allow": "allow", "advise": "allow", "block": "allow", "ask_human": "allow"},
    "advise": {"allow": "allow", "advise": "advise", "block": "advise", "ask_human": "advise"},
    "gate": {"allow": "allow", "advise": "advise", "block": "block", "ask_human": "block"},
    "ask_human": {
        "allow": "allow",
        "advise": "advise",
        "block": "block",
        "ask_human": "ask_human",
    },
}


def effective_level(harness_supports: Capability, user_choice: Capability) -> Capability:
    if _LEVEL_ORDER[harness_supports] <= _LEVEL_ORDER[user_choice]:
        return harness_supports
    return user_choice


def downgrade(verdict: Verdict, level: Capability) -> Verdict:
    """Return the verdict as it can be delivered at ``level``.

    The original decision is kept in ``downgraded_from`` so the record can show
    what ADR would have done, such as a would-have-blocked in observe mode.
    """
    delivered = _DECISION_FOR_LEVEL[level][verdict.decision]
    if delivered == verdict.decision:
        return verdict
    return verdict.model_copy(
        update={
            "decision": delivered,
            "downgraded_from": verdict.downgraded_from or verdict.decision,
            # Observe never reaches the agent, so there is nothing to tell it.
            "feedback": None if level == "observe" else verdict.feedback,
        }
    )
