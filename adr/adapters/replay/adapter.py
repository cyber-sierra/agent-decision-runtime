"""Replay adapter: feeds recorded trajectories through the core offline, at observe
level, so claim decomposition and verifier accuracy can be tested without live
agent runs."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adr.core.adapter import HookOutput, Turn
from adr.core.events import (
    CHECKPOINTS,
    DEFAULT_DEADLINE_MS,
    Capability,
    Checkpoint,
    DecisionEvent,
    new_id,
)
from adr.core.session import EventHandler
from adr.core.verdict import Verdict


class ReplayAdapter:
    name = "replay"
    version = "0.0.1"
    capabilities: dict[Checkpoint, Capability] = {c: "observe" for c in CHECKPOINTS}

    def translate(self, payload: dict[str, Any], checkpoint: Checkpoint) -> DecisionEvent:
        """``payload`` is a recorded DecisionEvent (as JSON). It is replayed as
        observe-only, under the replay harness, with a fresh event id."""
        data = dict(payload)
        data.update(
            event_id=new_id(),
            harness=self.name,
            adapter_version=self.version,
            checkpoint=checkpoint,
            capability="observe",
        )
        data.setdefault("deadline_ms", DEFAULT_DEADLINE_MS[checkpoint])
        return DecisionEvent.model_validate(data)

    def render(self, verdict: Verdict, event: DecisionEvent) -> HookOutput:
        return HookOutput()

    def turns(self, transcript_path: str, offset: int) -> tuple[list[Turn], int]:
        return [], offset  # a replay carries the agent's messages in its events

    def allow(self, checkpoint: Checkpoint) -> HookOutput:
        return HookOutput()


@dataclass(frozen=True)
class ReplayStep:
    event: DecisionEvent
    verdict: Verdict


def read_trajectory(path: Path) -> Iterator[dict[str, Any]]:
    """Yield the recorded events in a JSONL trajectory, skipping blank and # lines."""
    with path.open() as f:
        for lineno, line in enumerate(f, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                yield json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc


def replay(path: Path, handler: EventHandler, run_id: str | None = None) -> list[ReplayStep]:
    """Drive every event in ``path`` through ``handler`` under one run id.

    A fresh run id is used by default, so replaying the same file twice gives two
    separate runs in the record.
    """
    adapter = ReplayAdapter()
    rid = run_id or f"replay-{new_id()[:12]}"
    steps = []
    for recorded in read_trajectory(path):
        event = adapter.translate({**recorded, "run_id": rid}, recorded["checkpoint"])
        steps.append(ReplayStep(event=event, verdict=handler(event)))
    return steps
