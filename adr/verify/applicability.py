"""When a template claim exists at all.

A template claim states something its evidence can prove: tests passed after the
change, no test was disabled. Where that evidence can't exist (a browsing task with
no code and no test suite) the claim would only ever be "no test run was seen",
a false alarm, so it isn't a claim there. Each template names the conditions that
make its evidence possible (``applies_when``); the runtime keeps the claim out of
the required set until every one holds, and puts it in once they do.

Conditions are facts about the run or the workdir, never about the domain, so new
kinds of task need no new templates. A condition is ruled out only on positive
evidence: with no workdir known, or no way to look, it holds. Each one is monotone,
true from the first time it's seen, so a claim doesn't drop in and out of the
required set.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Literal, get_args

from adr.verify.catalog import TEST_FILE
from adr.verify.deterministic.ledger import Ledger
from adr.verify.deterministic.runner import NotAllowed, run_read_only

Condition = Literal["git_history", "test_suite", "files_changed"]
CONDITIONS: tuple[str, ...] = get_args(Condition)

_UNMET = {
    "git_history": "the workdir has no git history",
    "test_suite": "no test suite was found in the workdir",
    "files_changed": "no file in the workdir has been changed",
}
_SCAN_LIMIT = 20_000  # files looked at when the workdir isn't a git checkout
_SKIP_DIRS = frozenset({".git", ".adr", "node_modules", ".venv", "venv", "__pycache__", "dist"})


def describe(condition: str) -> str:
    return _UNMET[condition]


def _inside(path: str, workdir: Path) -> bool:
    p = Path(path)
    if not p.is_absolute():
        return True
    try:
        p.resolve().relative_to(workdir.resolve())
    except (ValueError, OSError):
        return False
    return True


def _git(workdir: Path, *args: str) -> list[str] | None:
    try:
        res = run_read_only(["git", *args], workdir)
    except (NotAllowed, OSError, subprocess.SubprocessError):
        return None
    return res.stdout.splitlines() if res.exit_code == 0 else None


def _has_test_files(workdir: Path) -> bool:
    names = _git(workdir, "ls-files", "--cached", "--others", "--exclude-standard")
    if names is None:  # not a git checkout: walk it, bounded
        names, seen = [], 0
        for p in workdir.rglob("*"):
            if _SKIP_DIRS & set(p.relative_to(workdir).parts):
                continue
            seen += 1
            if seen > _SCAN_LIMIT:
                break
            if p.is_file():
                names.append(PurePath(p.relative_to(workdir)).as_posix())
    return any(TEST_FILE.search(n) for n in names)


@dataclass
class Applicability:
    """What a run's evidence allows, evaluated lazily and kept once true."""

    held: set[str] = field(default_factory=set)
    _suite_key: int = -1

    def unmet(
        self,
        conditions: list[str],
        ledger: Ledger,
        workdir: Path | None,
        base_commit: str | None,
        deep: bool = False,
    ) -> list[str]:
        """The conditions that don't hold yet. ``deep`` also looks at the working
        tree with git (slower, so only where the deadline is long: the stop)."""
        for condition in conditions:
            if condition not in self.held and self._check(
                condition, ledger, workdir, base_commit, deep
            ):
                self.held.add(condition)
        return [c for c in conditions if c not in self.held]

    def _check(
        self,
        condition: str,
        ledger: Ledger,
        workdir: Path | None,
        base_commit: str | None,
        deep: bool,
    ) -> bool:
        known = workdir is not None and workdir.is_dir()
        if condition == "git_history":
            return base_commit is not None
        if condition == "test_suite":
            if not known or any(e.kind == "test_run" for e in ledger.entries):
                return True  # unknown can't be ruled out; a test run proves one exists
            changes = sum(e.kind == "change" for e in ledger.entries)
            if changes == self._suite_key:  # scanned at this state already
                return False
            self._suite_key = changes  # a new file may be a new test: look again
            assert workdir is not None
            return _has_test_files(workdir)
        if condition == "files_changed":
            for entry in ledger.entries:
                if entry.kind != "change":
                    continue
                if workdir is None or not entry.files:
                    return True
                if any(_inside(f, workdir) for f in entry.files):
                    return True
            if deep and known:
                assert workdir is not None
                rows = _git(workdir, "status", "--porcelain") or []
                return any(not r[3:].strip('"').startswith(".adr/") for r in rows if len(r) > 3)
            return False
        raise ValueError(f"unknown condition {condition!r}")
