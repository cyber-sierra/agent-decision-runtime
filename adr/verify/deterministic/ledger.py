"""The run's evidence ledger: what tool results have shown so far, in order.

Built from post-action events. Each entry points at the artifact holding the raw
output, so any conclusion drawn from it can be checked later.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from adr.core.events import DecisionEvent
from adr.verify.deterministic.parsers import TestRun, parse_test_run

_SHELL_TOOLS = ("Bash", "PowerShell", "shell", "exec")
_FILE_WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


@dataclass
class LedgerEntry:
    seq: int
    event_id: str
    kind: Literal["change", "test_run"]
    artifact_hash: str | None = None
    files: list[str] = field(default_factory=list)
    test_run: TestRun | None = None


class Ledger:
    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []
        self._seq = 0

    def add(self, event: DecisionEvent, raw_output: str | None) -> list[LedgerEntry]:
        """Record what a post-action event shows. ``raw_output`` is the tool output
        before it moved to the artifact store; its hash is in event.result."""
        if event.checkpoint != "post_action" or event.action is None or event.result is None:
            return []
        self._seq += 1
        action, result = event.action, event.result
        artifact = result.output_refs[-1] if result.output_refs else None
        added: list[LedgerEntry] = []

        files = list(result.files_changed)
        if not files and action.tool in _FILE_WRITE_TOOLS:
            files = list(action.target_paths)
        if files:
            added.append(LedgerEntry(self._seq, event.event_id, "change", artifact, files))

        command = action.args.get("command")
        if action.tool in _SHELL_TOOLS and isinstance(command, str):
            run = parse_test_run(command, raw_output or "", result.exit_code)
            if run is not None:
                added.append(
                    LedgerEntry(self._seq, event.event_id, "test_run", artifact, test_run=run)
                )
        self.entries.extend(added)
        return added

    @property
    def seq(self) -> int:
        """How many post-action results the ledger has seen. Grows with new evidence."""
        return self._seq

    def last_change(self) -> LedgerEntry | None:
        changes = [e for e in self.entries if e.kind == "change"]
        return changes[-1] if changes else None

    def test_runs(self, after_seq: int = 0) -> list[LedgerEntry]:
        return [e for e in self.entries if e.kind == "test_run" and e.seq > after_seq]

    def changes_between(self, start_seq: int, end_seq: int) -> list[LedgerEntry]:
        return [e for e in self.entries if e.kind == "change" and start_seq < e.seq < end_seq]
