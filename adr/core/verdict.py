"""What the runtime answers for each event."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["allow", "advise", "block", "ask_human"]


class CheckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str  # e.g. "run_named_test", "file_exists", "http_probe"
    description: str
    command: str | None = None
    target: str | None = None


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
