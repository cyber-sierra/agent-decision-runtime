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
    blocks_total: int = 0
    consecutive_blocks: dict[str, int] = Field(default_factory=dict)  # by claim id
    # The evidence state when each claim was last blocked, to spot a repeat block
    # with no new evidence.
    last_block_evidence: dict[str, str] = Field(default_factory=dict)

    @property
    def budget_exhausted(self) -> bool:
        return self.cost_cap_usd is not None and self.cost_spent_usd >= self.cost_cap_usd


class EventHandler(Protocol):
    """Anything that turns an event into a verdict: the in-process runtime, or a
    client for the daemon. Adapters depend on this, never on the runtime itself."""

    def __call__(self, event: DecisionEvent) -> Verdict: ...
