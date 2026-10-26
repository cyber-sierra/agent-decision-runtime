"""The run's evidence ledger: what tool results have shown so far, in order.

Built from post-action events. Each entry points at the artifact holding the raw
output, so any conclusion drawn from it can be checked later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from adr.core.events import DecisionEvent
from adr.verify.deterministic.parsers import (
    Runner,
    TestRun,
    build_test_run,
    command_words,
    output_text,
    segment_runner,
    segments,
    split_pytest_output,
)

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


_GIT_WRITES = frozenset(
    {"stash", "checkout", "restore", "apply", "reset", "am", "cherry-pick", "revert", "switch"}
    | {"merge", "pull", "rebase", "mv", "rm"}
)
_REDIRECT = re.compile(r"^\d?>>?(.*)$")


def _writes_files(seg: list[str]) -> bool:
    """Whether one command segment changes files: git stash and friends, sed -i,
    cp, mv, a > redirect. shortcut: a script that writes files (python - <<EOF)
    isn't seen here; the call's changed-file list covers it, placed before the
    call's test runs. Upgrade if agents test before such a script in one call."""
    words = command_words(seg)
    if not words:
        return False
    base, rest = words[0].rsplit("/", 1)[-1], words[1:]
    if base == "git":
        sub = [a for a in rest if not a.startswith("-")]
        if sub[:1] == ["stash"]:
            return sub[1:2] not in (["list"], ["show"])
        return bool(sub) and sub[0] in _GIT_WRITES
    if base in ("cp", "mv", "rm", "patch", "tee", "truncate", "touch"):
        return True
    if base == "sed" and any(a.startswith(("-i", "--in-place")) for a in rest):
        return True
    for i, word in enumerate(words):
        m = _REDIRECT.match(word)
        if m:
            target = m.group(1) or (words[i + 1] if i + 1 < len(words) else "")
            if target and not target.startswith("&") and target != "/dev/null":
                return True
    return False


def _shell_steps(command: str, text: str, exit_code: int | None) -> list[TestRun | None]:
    """What one shell call that ran tests did, in order: None for a step that
    changed files, a TestRun for each test run. pytest output is split per run by
    its summary lines; the call's exit code belongs to its last run only. A call
    without test runs gives nothing: its changed-file list is the better record."""
    plan: list[tuple[list[str], tuple[Runner, list[str]] | None]] = []
    for seg in segments(command):
        found = segment_runner(seg)
        if found or _writes_files(seg):
            plan.append((seg, found))
    tests = [found for _, found in plan if found]
    if not tests:
        return []
    chunks = split_pytest_output(text) if tests[0][0] == "pytest" else []
    chunks = chunks or [text]
    steps: list[TestRun | None] = []
    used = 0
    for seg, found in plan:
        if found is None:
            if steps[-1:] != [None]:
                steps.append(None)
            continue
        if used >= len(chunks):
            continue  # no output left for this run (cut off, or never ran)
        # More runs in the output than in the command: the last runner ran them.
        mine = chunks[used:] if found is tests[-1] else chunks[used : used + 1]
        for chunk in mine:
            runner, args = found
            steps.append(build_test_run(runner, args, " ".join(seg), chunk, None))
        used += len(mine)
    runs = [s for s in steps if s is not None]
    if runs:
        runs[-1].exit_code = exit_code
    return steps


class Ledger:
    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []
        self._seq = 0

    def add(self, event: DecisionEvent, raw_output: str | None) -> list[LedgerEntry]:
        """Record what a post-action event shows. ``raw_output`` is the tool output
        before it moved to the artifact store; its hash is in event.result. Each
        entry gets its own position, so a test run that follows a change in the
        same shell call counts as after it."""
        if event.checkpoint != "post_action" or event.action is None or event.result is None:
            return []
        self._seq += 1
        action, result = event.action, event.result
        artifact = result.output_refs[-1] if result.output_refs else None
        added: list[LedgerEntry] = []

        def entry(kind: Literal["change", "test_run"], run: TestRun | None = None) -> None:
            if added:
                self._seq += 1
            files = files_changed if kind == "change" else []
            added.append(LedgerEntry(self._seq, event.event_id, kind, artifact, files, run))

        files_changed = list(result.files_changed)
        if not files_changed and action.tool in _FILE_WRITE_TOOLS:
            files_changed = list(action.target_paths)

        command = action.args.get("command")
        steps: list[TestRun | None] = []
        if action.tool in _SHELL_TOOLS and isinstance(command, str):
            steps = _shell_steps(command, output_text(raw_output or ""), result.exit_code)
        if files_changed and None not in steps:
            entry("change")
        for step in steps:
            if step is None:
                entry("change")
            else:
                entry("test_run", step)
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
