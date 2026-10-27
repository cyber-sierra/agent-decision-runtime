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
    # A paid call came back with no cost (a model missing from the price table, or
    # a timeout that may be billed). With a cap set, that stops further paid calls,
    # since spend can't be bounded; the free gate keeps running.
    cost_unknown: bool = False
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
        if cost_usd is None:
            self.cost_unknown = True
        else:
            self.cost_spent_usd += cost_usd


class EventHandler(Protocol):
    """Anything that turns an event into a verdict: the in-process runtime, or a
    client for the daemon. Adapters depend on this, never on the runtime itself."""

    def __call__(self, event: DecisionEvent) -> Verdict: ...
