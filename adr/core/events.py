"""The event contract every adapter translates its harness's hooks into."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Checkpoint = Literal["task_start", "pre_action", "post_action", "plan_change", "pre_completion"]
Capability = Literal["observe", "advise", "gate", "ask_human"]
SideEffectClass = Literal["read_only", "local_write", "external"]

CHECKPOINTS: tuple[Checkpoint, ...] = (
    "task_start",
    "pre_action",
    "post_action",
    "plan_change",
    "pre_completion",
)

# p95 latency budgets from the design's non-functional targets. task_start has no
# target in the design; it allows for one decomposer call.
DEFAULT_DEADLINE_MS: dict[Checkpoint, int] = {
    "task_start": 10_000,
    "pre_action": 1_500,
    "post_action": 1_000,
    "plan_change": 5_000,
    "pre_completion": 60_000,
}


def new_id() -> str:
    return uuid.uuid4().hex


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskContext(_Model):
    request: str
    workdir: str
    task_type: str | None = None


class Action(_Model):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    target_paths: list[str] = Field(default_factory=list)
    # None until the risk gate classifies it; adapters may pre-fill it when the
    # harness tells them.
    side_effect_class: SideEffectClass | None = None


class ActionResult(_Model):
    exit_code: int | None = None
    # Raw output travels from the adapter to the daemon only; the daemon moves it
    # into the artifact store, fills output_refs and clears this field.
    output: str | None = None
    output_refs: list[str] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)


class DecisionEvent(_Model):
    event_id: str = Field(default_factory=new_id)
    run_id: str
    harness: str
    adapter_version: str
    checkpoint: Checkpoint
    capability: Capability
    task: TaskContext | None = None
    action: Action | None = None
    result: ActionResult | None = None
    agent_message: str | None = None
    # The harness's own name for the hook that fired, such as "PostToolUseFailure",
    # when one checkpoint maps to several native hooks. Adapters render with it.
    native_event: str | None = None
    # Where the harness keeps the session's transcript, so the daemon can record
    # what the agent said between hooks (its turns), not only at the stop.
    transcript_path: str | None = None
    deadline_ms: int
