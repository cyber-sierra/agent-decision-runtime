"""The in-run path: event in, verdict out, everything recorded.

M0 runs a stub pipeline that allows every event. Later milestones slot the risk
gate, claim engine, verifier router, critic and composer into ``_decide``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from adr.adapters.registry import get_adapter
from adr.core.capability import downgrade, effective_level
from adr.core.events import Capability, DecisionEvent, new_id
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore

# The shipped default (design: advise everywhere; gate and ask-human are opt-in).
DEFAULT_LEVEL: Capability = "advise"


class Runtime:
    def __init__(
        self,
        store: RecordStore,
        artifacts: ArtifactStore,
        user_levels: dict[str, Capability] | None = None,
    ) -> None:
        self.store = store
        self.artifacts = artifacts
        self._user_levels = user_levels or {}
        self._runs: dict[str, RunState] = {}

    def _run_for(self, event: DecisionEvent) -> RunState:
        run = self._runs.get(event.run_id)
        if run is None:
            run = RunState(
                run_id=event.run_id,
                harness=event.harness,
                adapter_version=event.adapter_version,
                capability=effective_level(
                    event.capability, self._user_levels.get(event.harness, DEFAULT_LEVEL)
                ),
            )
            self._runs[event.run_id] = run
            self.store.ensure_run(run)
        return run

    def _store_output(self, event: DecisionEvent) -> DecisionEvent:
        """Move raw tool output into the artifact store, keeping only its hash."""
        if event.result is None or event.result.output is None:
            return event
        digest = self.artifacts.put_text(event.result.output)
        self.store.record_evidence(digest, event.run_id, "command_output", event.event_id)
        result = event.result.model_copy(
            update={"output": None, "output_refs": [*event.result.output_refs, digest]}
        )
        return event.model_copy(update={"result": result})

    def _decide(self, event: DecisionEvent, run: RunState) -> Verdict:
        return Verdict(decision="allow", record_id=new_id())

    def handle(self, event: DecisionEvent) -> Verdict:
        run = self._run_for(event)
        event = self._store_output(event)
        self.store.record_event(event)
        # Each event is capped by what its own checkpoint supports, as well as by
        # the run's level.
        level = effective_level(event.capability, run.capability)
        verdict = downgrade(self._decide(event, run), level)
        self.store.record_verdict(event, verdict)
        return verdict

    __call__ = handle

    def status(self, run_id: str) -> dict[str, Any] | None:
        run = self.store.get_run(run_id)
        if run is None:
            return None
        verdicts = self.store.verdicts_for_run(run_id)
        counts: dict[str, int] = {}
        for v in verdicts:
            counts[v["decision"]] = counts.get(v["decision"], 0) + 1
        return {
            "run": run,
            "events": len(self.store.events_for_run(run_id)),
            "unchecked": len(self.store.unchecked_for_run(run_id)),
            "verdicts": counts,
            "claims": self.store.latest_claims(run_id),
        }

    def ingest_spool(self, spool: Path) -> int:
        """Record events the hook could not deliver as unchecked. Returns how many."""
        if not spool.exists():
            return 0
        claimed = spool.with_name(f"{spool.name}.{os.getpid()}.{time.time_ns()}")
        try:
            os.replace(spool, claimed)
        except FileNotFoundError:
            return 0
        count = 0
        for line in claimed.read_text().splitlines():
            if line.strip():
                self._ingest_entry(json.loads(line))
                count += 1
        claimed.unlink()
        return count

    def _ingest_entry(self, entry: dict[str, Any]) -> None:
        reason = str(entry.get("reason", "unknown"))
        event: DecisionEvent | None = None
        if entry.get("event"):
            event = DecisionEvent.model_validate(entry["event"])
        elif entry.get("payload") is not None:
            try:
                event = get_adapter(entry["harness"]).translate(
                    entry["payload"], entry["checkpoint"]
                )
            except Exception as exc:  # noqa: BLE001 - keep the note even if untranslatable
                reason = f"{reason}; untranslatable: {exc}"
        if event is None:
            self.store.record_unchecked(new_id(), "unknown", reason)
            return
        # A hook that timed out may have reached the daemon anyway; then the event
        # is already recorded and only the unchecked note is new.
        if not self.store.has_event(event.event_id):
            self._run_for(event)
            self.store.record_event(self._store_output(event))
        self.store.record_unchecked(event.event_id, event.run_id, reason)
