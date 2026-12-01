"""What the runtime answers for each event."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["allow", "advise", "block", "ask_human"]


class CheckSpec(BaseModel):
    """One check from the check catalog (adr/verify/catalog.py), with its typed
    parameters. A parameter value may be a slot, ``{"slot": "<name>"}``, filled in
    from the run's evidence when the check is evaluated."""

    model_config = ConfigDict(extra="forbid")

    kind: str  # a catalog check kind, e.g. "test_passes_after_change", "file_exists"
    params: dict[str, Any] = Field(default_factory=dict)
    description: str  # what the agent is asked to do if the check is handed to it
    command: str | None = None  # a suggested command, when one is known


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Decision
    feedback: str | None = None
    required_checks: list[CheckSpec] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    record_id: str
    # Set when the effective capability level forced a weaker decision. In observe
    # mode a downgraded block is the "would-have-blocked" record.
    downgraded_from: Decision | None = None
    # A one-line progress note for the user, never the agent, such as "ADR: 2 of 4
    # required claims supported". Set only when it changed, so it doesn't repeat on
    # every tool call.
    user_status: str | None = None
    # Information for the agent that isn't an intervention, such as the parts of the
    # request at task start. Delivered alongside an allow; no decision changes.
    context: str | None = None
