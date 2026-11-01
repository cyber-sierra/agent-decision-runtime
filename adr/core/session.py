"""Per-run state the runtime keeps between events."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field

from adr.core.events import Capability, DecisionEvent
from adr.core.verdict import Verdict


class RunState(BaseModel):
    run_id: str
    harness: str
    adapter_version: str
    capability: Capability  # effective level for this run
    policy_version: str | None = None
    config_hash: str | None = None
    cost_cap_usd: float | None = None
    cost_spent_usd: float = 0.0
    # A paid call whose billing is genuinely uncertain (a timeout that may still
    # have been charged) stops further paid calls, since spend can't be bounded;
    # the free gate keeps running. This is not the same as a call that succeeded
    # but whose model has no price-table entry: that one's result is used
    # normally (see cost_unpriced) and never blocks anything.
    cost_unknown: bool = False
    # A successful call ADR can't price (the model isn't in PRICES_PER_MTOK).
    # Informational only: nothing is uncertain about it, it just isn't counted
    # toward cost_spent_usd or the cap. Not reconstructed on eviction/reload.
    cost_unpriced: bool = False
    blocks_total: int = 0
    consecutive_blocks: dict[str, int] = Field(default_factory=dict)  # by claim id
    # The evidence state when each claim was last blocked, to spot a repeat block
    # with no new evidence.
    last_block_evidence: dict[str, str] = Field(default_factory=dict)

    @property
    def budget_exhausted(self) -> bool:
        return self.cost_cap_usd is not None and self.cost_spent_usd >= self.cost_cap_usd

    @property
    def paid_calls_allowed(self) -> bool:
        return not self.budget_exhausted and not (
            self.cost_unknown and self.cost_cap_usd is not None
        )

    def spend(self, cost_usd: float | None) -> None:
        """A call whose billing is genuinely uncertain reports cost_usd=None here.
        Anything else — a real cost, 0.0 included — is just added."""
        if cost_usd is None:
            self.cost_unknown = True
        else:
            self.cost_spent_usd += cost_usd

    def spend_unpriced(self) -> None:
        """A call that succeeded but whose price ADR doesn't know. Use its result
        as normal; this only flags the run's total cost as partial."""
        self.cost_unpriced = True


class EventHandler(Protocol):
    """Anything that turns an event into a verdict: the in-process runtime, or a
    client for the daemon. Adapters depend on this, never on the runtime itself."""

    def __call__(self, event: DecisionEvent) -> Verdict: ...
