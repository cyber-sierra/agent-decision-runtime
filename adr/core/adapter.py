"""The contract every harness adapter implements. Adapters hold no decision logic:
they translate a hook payload into a DecisionEvent and a Verdict back into the
harness's native hook response."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from adr.core.events import Capability, Checkpoint, DecisionEvent
from adr.core.verdict import Verdict


@dataclass(frozen=True)
class HookOutput:
    stdout: str = ""
    exit_code: int = 0


class HarnessAdapter(Protocol):
    name: str
    version: str
    # The strongest level the harness supports at each checkpoint it can see.
    # A checkpoint missing here is one the harness has no hook for.
    capabilities: dict[Checkpoint, Capability]

    def translate(self, payload: dict[str, Any], checkpoint: Checkpoint) -> DecisionEvent: ...

    def render(self, verdict: Verdict, event: DecisionEvent) -> HookOutput:
        """The native response delivering ``verdict`` for the hook ``event`` came from."""
        ...

    def allow(self, checkpoint: Checkpoint) -> HookOutput:
        """The response that lets the agent carry on untouched. Used to fail open."""
        ...
