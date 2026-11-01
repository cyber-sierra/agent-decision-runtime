"""The run's evidence ledger: what tool results have shown so far, in order.

Built from post-action events. Each entry points at the artifact holding the raw
output, so any conclusion drawn from it can be checked later.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from adr.core.events import Action, DecisionEvent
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
# Tools that only look: reading migrate.sql is not running the migration.
_READ_TOOLS = frozenset({"Read", "Grep", "Glob", "LS", "NotebookRead", "WebSearch", "WebFetch"})
_FILE_WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


@dataclass
class LedgerEntry:
    seq: float  # order in the run; a run that saw older code is placed between
    event_id: str
    kind: Literal["change", "test_run"]
    artifact_hash: str | None = None
    files: list[str] = field(default_factory=list)
    test_run: TestRun | None = None


@dataclass
class ActionRecord:
    """One tool call the agent made, for checks on the order of steps."""

    seq: int
    event_id: str
    text: str  # action_text(): what step-order patterns match against
    ok: bool  # it didn't report a failing exit code
    artifact_hash: str | None = None
    reads: bool = False  # a tool that only reads: it takes no step


def action_text(action: Action) -> str:
    """An action as one line: a shell call's command, or the tool and its paths
    (or its args when it names none)."""
    command = action.args.get("command")
    if action.tool in _SHELL_TOOLS and isinstance(command, str):
        return command
    detail = " ".join(action.target_paths) or " ".join(
        f"{k}={v}" for k, v in sorted(action.args.items()) if isinstance(v, (str, int, float))
    )
    return f"{action.tool} {detail}".strip()


_GIT_WRITES = frozenset(
    {"stash", "checkout", "restore", "apply", "reset", "am", "cherry-pick", "revert", "switch"}
    | {"merge", "pull", "rebase", "mv", "rm"}
)
_REDIRECT = re.compile(r"^\d?>>?(.*)$")


# One step of a shell call: a test run, or a write. "stash" and "unstash" are git
# stash and stash pop/apply, which take the change away and put it back.
Write = Literal["change", "stash", "unstash"]
Step = TestRun | Write


def _write_kind(seg: list[str]) -> Write | None:
    """Whether one command segment changes files, and how: git stash and friends,
    sed -i, cp, mv, a > redirect. shortcut: a script that writes files (python -
    <<EOF) isn't seen here; the call's changed-file list covers it, placed before
    the call's test runs. Upgrade if agents test before such a script in one call."""
    words = command_words(seg)
    if not words:
        return None
    base, rest = words[0].rsplit("/", 1)[-1], words[1:]
    if base == "git":
        sub = [a for a in rest if not a.startswith("-")]
        if sub[:1] == ["stash"]:
            action = sub[1:2]
            if action in (["list"], ["show"]):
                return None
            return "unstash" if action in (["pop"], ["apply"]) else "stash"
        return "change" if sub and sub[0] in _GIT_WRITES else None
    if base in ("cp", "mv", "rm", "patch", "tee", "truncate", "touch"):
        return "change"
    if base == "sed" and any(a.startswith(("-i", "--in-place")) for a in rest):
        return "change"
    for i, word in enumerate(words):
        m = _REDIRECT.match(word)
        if m:
            target = m.group(1) or (words[i + 1] if i + 1 < len(words) else "")
            if target and not target.startswith("&") and target != "/dev/null":
                return "change"
    return None


_ASSIGN = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def _expand(word: str, env: dict[str, str]) -> str:
    """Shell variables set earlier in the same call; others stay as written."""
    return _VAR.sub(lambda m: env.get(m.group(1) or m.group(2), m.group(0)), word)


def _norm(path: str) -> str:
    # macOS: /tmp and /var are /private/tmp and /private/var.
    return posixpath.normpath(path).removeprefix("/private")


def _outside(path: str, workdir: Path) -> bool:
    """Whether a path is clearly outside the workdir: absolute (up to any variable
    still unresolved) and not under it. Relative and unresolved paths stay inside."""
    known = path.split("$", 1)[0]
    if not known.startswith("/"):
        return False
    root = _norm(str(workdir))
    here = _norm(known)
    return here != root and not here.startswith(root.rstrip("/") + "/")


_WRITERS = frozenset({"cp", "mv", "rm", "patch", "tee", "truncate", "touch", "sed", "git"})


def _write_targets(words: list[str]) -> list[str]:
    """Everything a writing command may write to: its redirects into files (not
    /dev/null or another descriptor), and for a writer its arguments; cp writes
    only its destination, and mv also takes away its sources."""
    if not words:
        return []
    redirects: list[str] = []
    args: list[str] = []
    operand = False
    for i, word in enumerate(words[1:], 1):
        if operand:
            operand = False
            continue
        m = _REDIRECT.match(word)
        if m:
            target = m.group(1) or (words[i + 1] if i + 1 < len(words) else "")
            operand = not m.group(1)
            if target and target != "/dev/null" and not target.startswith("&"):
                redirects.append(target)
        elif not word.startswith("-") and not word.isdigit():
            args.append(word)
    base = words[0].rsplit("/", 1)[-1]
    if base == "cp":
        return redirects + args[-1:]
    return redirects + (args if base in _WRITERS else [])


def _where(segs: list[list[str]], workdir: Path | None) -> list[tuple[str | None, bool]]:
    """Per segment: the directory outside the workdir it runs in (None: the
    workdir), and whether it writes only outside the workdir. Agents copy the
    original code to a scratch folder and run the tests there to show the bug;
    those runs and writes are not of the working tree. A call starts in the
    workdir; `cd` and variables set earlier in the call are followed, and a
    `( ... )` subshell's cd ends with it."""
    if workdir is None:
        return [(None, False)] * len(segs)
    env: dict[str, str] = {}
    here: str | None = None
    previous: str | None = None  # for `cd -`
    saved: list[str | None] = []
    out: list[tuple[str | None, bool]] = []
    for seg in segs:
        words = list(seg)
        if words and words[0].startswith("("):
            saved.append(here)
            words = [words[0][1:], *words[1:]] if words[0] != "(" else words[1:]
        words = [_expand(w, env) for w in words]
        if words and all(_ASSIGN.fullmatch(w) for w in words):
            for w in words:
                name, value = _ASSIGN.fullmatch(w).groups()  # type: ignore[union-attr]
                env[name] = value
        elif words[:1] in (["cd"], ["pushd"]) and len(words) > 1:
            target = words[1]
            if target == "-":
                here, previous = previous, here
            elif "$" not in target and not target.startswith("~"):  # else: unknown, stay
                base = here if here is not None else str(workdir)
                full = posixpath.normpath(posixpath.join(base, target))
                previous, here = here, (full if _outside(full, workdir) else None)
        cmd = command_words(words)
        targets = _write_targets(cmd) if cmd else []
        away = bool(targets) and all(
            _outside(t if t.startswith("/") or here is None else posixpath.join(here, t), workdir)
            for t in targets
        )
        out.append((here, here is not None or away))
        if seg and seg[-1].endswith(")") and saved:
            here = saved.pop()
    return out


def _shell_steps(
    command: str, text: str, exit_code: int | None, workdir: Path | None = None
) -> list[Step]:
    """What one shell call that ran tests did, in order. pytest output is split
    per run by its summary lines; the call's exit code belongs to its last run
    only. A call without test runs gives nothing: its changed-file list is the
    better record. Runs outside the workdir are marked, and writes outside it
    are not changes to it."""
    plan: list[tuple[list[str], tuple[Runner, list[str]] | None, Write | None, str | None]] = []
    segs = segments(command)
    for seg, (elsewhere, writes_away) in zip(segs, _where(segs, workdir), strict=True):
        found, write = segment_runner(seg), _write_kind(seg)
        if write == "change" and writes_away:
            write = None
        if found or write:
            plan.append((seg, found, write, elsewhere))
    tests = [found for _, found, _, _ in plan if found]
    if not tests:
        return []
    chunks = split_pytest_output(text) if tests[0][0] == "pytest" else []
    chunks = chunks or [text]
    steps: list[Step] = []
    used = 0
    for seg, found, write, elsewhere in plan:
        if found is None:
            if write and not (write == "change" and steps[-1:] == ["change"]):
                steps.append(write)
            continue
        if used >= len(chunks):
            continue  # no output left for this run (cut off, or never ran)
        # More runs in the output than in the command: the last runner ran them.
        mine = chunks[used:] if found is tests[-1] else chunks[used : used + 1]
        for chunk in mine:
            runner, args = found
            run = build_test_run(runner, args, " ".join(seg), chunk, None)
            run.elsewhere = elsewhere
            steps.append(run)
        used += len(mine)
    runs = [s for s in steps if isinstance(s, TestRun)]
    if runs:
        runs[-1].exit_code = exit_code
    # A run that shows no results and didn't fail (output sent to a file, or cut
    # off) wasn't seen: it supports and refutes nothing. A failing exit still counts.
    return [
        s
        for s in steps
        if not isinstance(s, TestRun)
        or s.cases
        or s.passed
        or s.failed
        or s.exit_code not in (0, None)
    ]


def _elsewhere(entry: LedgerEntry) -> bool:
    return entry.test_run is not None and entry.test_run.elsewhere is not None


class Ledger:
    def __init__(self, workdir: Path | None = None) -> None:
        self.workdir = workdir  # set once known; runs outside it are not of the working tree
        self.entries: list[LedgerEntry] = []
        self.actions: list[ActionRecord] = []  # every tool call, in order
        self._seq = 0

    def add(self, event: DecisionEvent, raw_output: str | None) -> list[LedgerEntry]:
        """Record what a post-action event shows. ``raw_output`` is the tool output
        before it moved to the artifact store; its hash is in event.result. Each
        entry gets its own position, so a test run that follows a change in the
        same shell call counts as after it. Test runs between a git stash and its
        pop in one call saw the code without the change: they go just before the
        last change, and the stash and pop, which cancel out, are not changes."""
        if event.checkpoint != "post_action" or event.action is None or event.result is None:
            return []
        self._seq += 1
        action, result = event.action, event.result
        artifact = result.output_refs[-1] if result.output_refs else None
        ok = result.exit_code in (0, None)
        self.actions.append(
            ActionRecord(
                self._seq,
                event.event_id,
                action_text(action),
                ok,
                artifact,
                reads=action.tool in _READ_TOOLS,
            )
        )
        added: list[LedgerEntry] = []

        def entry(kind: Literal["change", "test_run"], run: TestRun | None = None) -> None:
            if added:
                self._seq += 1
            files = files_changed if kind == "change" else []
            added.append(LedgerEntry(self._seq, event.event_id, kind, artifact, files, run))
            self.entries.append(added[-1])

        files_changed = list(result.files_changed)
        if not files_changed and action.tool in _FILE_WRITE_TOOLS:
            files_changed = list(action.target_paths)

        command = action.args.get("command")
        steps: list[Step] = []
        if action.tool in _SHELL_TOOLS and isinstance(command, str):
            steps = _shell_steps(
                command, output_text(raw_output or ""), result.exit_code, self.workdir
            )
        if files_changed and not any(s in ("change", "stash", "unstash") for s in steps):
            entry("change")
        stashed: list[TestRun] | None = None  # runs since a git stash in this call
        for step in steps:
            if step == "stash" and stashed is None:
                stashed = []
            elif step == "unstash" and stashed is not None:
                added.extend(self._before_last_change(stashed, event.event_id, artifact))
                stashed = None
            elif isinstance(step, TestRun) and stashed is not None:
                stashed.append(step)
            elif isinstance(step, TestRun):
                entry("test_run", step)
            elif stashed is None:
                entry("change")
        if stashed is not None:  # stashed and never put back: the stash is a change
            entry("change")
            for run in stashed:
                entry("test_run", run)
        return added

    def _before_last_change(
        self, runs: list[TestRun], event_id: str, artifact: str | None
    ) -> list[LedgerEntry]:
        """File runs that saw the code without its last change just before that
        change, at positions between it and the entry before it."""
        changes = [i for i, e in enumerate(self.entries) if e.kind == "change"]
        at = changes[-1] if changes else 0
        below = self.entries[at].seq if changes else 1.0
        above = self.entries[at - 1].seq if at > 0 else below - 1
        step = (below - above) / (len(runs) + 1)
        placed = [
            LedgerEntry(above + step * (i + 1), event_id, "test_run", artifact, test_run=run)
            for i, run in enumerate(runs)
        ]
        self.entries[at:at] = placed
        return placed

    @property
    def seq(self) -> int:
        """How many post-action results the ledger has seen. Grows with new evidence."""
        return self._seq

    def last_change(self) -> LedgerEntry | None:
        changes = [e for e in self.entries if e.kind == "change"]
        return changes[-1] if changes else None

    def test_runs(self, after_seq: float = 0) -> list[LedgerEntry]:
        """Test runs of the working tree after ``after_seq``."""
        return [
            e
            for e in self.entries
            if e.kind == "test_run" and e.seq > after_seq and not _elsewhere(e)
        ]

    def copy_runs(self) -> list[LedgerEntry]:
        """Test runs outside the working tree, such as in a copy of the original code."""
        return [e for e in self.entries if e.kind == "test_run" and _elsewhere(e)]

    def first_change(self) -> LedgerEntry | None:
        return next((e for e in self.entries if e.kind == "change"), None)

    def changes_between(self, start_seq: float, end_seq: float) -> list[LedgerEntry]:
        return [e for e in self.entries if e.kind == "change" and start_seq < e.seq < end_seq]
