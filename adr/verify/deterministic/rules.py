"""T0 rules: settle a claim from evidence already in the ledger, at no cost.

Each rule answers supported, refuted or uncertain (never a forced yes or no) with
a one-sentence reason that names the evidence, for the Gap line of feedback.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from adr.core.claims import ClaimStatus, EvidenceRef
from adr.verify.deterministic.ledger import ActionRecord, Ledger, LedgerEntry
from adr.verify.deterministic.parsers import TestRun, TestStatus, detect_runner, positional


@dataclass
class RuleResult:
    status: ClaimStatus
    reason: str
    evidence: list[EvidenceRef] = field(default_factory=list)


def _ref(entry: LedgerEntry, stance: Literal["supports", "refutes"], note: str) -> EvidenceRef:
    return EvidenceRef(
        artifact_hash=entry.artifact_hash or f"event:{entry.event_id}",
        kind="test_output",
        stance=stance,
        note=note,
    )


def _names(names: list[str], limit: int = 3) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _covers(run: TestRun, name: str) -> bool:
    """Whether ``run`` ran test ``name``: a suite run ran everything; a targeted
    run ran the tests under the paths it names."""
    if run.scope == "suite":
        return True
    detected = detect_runner(run.command)
    for path in positional(detected[0], detected[1]) if detected else []:
        path = path.removeprefix("./").rstrip("/")
        if name == path or name.startswith((path + "/", path + "::")):
            return True
    return False


def _timelines(ledger: Ledger) -> dict[str, list[tuple[LedgerEntry, TestStatus]]]:
    """Per test, every result in order. Runs without per-test lines are keyed by
    their command. A run that names only some tests (pytest -q lists failures
    only) still settles the others it covered: a passing run passes them, and a
    run that lists every test drops the ones it no longer has (renamed or
    deleted), so they can't "still fail"."""
    timelines: dict[str, list[tuple[LedgerEntry, TestStatus]]] = {}
    for entry in ledger.test_runs():
        run = entry.test_run
        assert run is not None
        listed = sum(1 for s in run.cases.values() if s != "skipped")
        lists_all = bool(run.cases) and 0 < run.passed + run.failed <= listed
        for name in [n for n in timelines if not n.startswith("`") and n not in run.cases]:
            if not _covers(run, name):
                continue
            if lists_all:
                del timelines[name]
            elif run.ok:
                timelines[name].append((entry, "passed"))
        if run.cases:
            for name, status in run.cases.items():
                timelines.setdefault(name, []).append((entry, status))
        else:
            overall: TestStatus = "passed" if run.ok else "failed"
            timelines.setdefault(f"`{run.command}`", []).append((entry, overall))
    return timelines


def _action_ref(
    record: ActionRecord, stance: Literal["supports", "refutes"], note: str
) -> EvidenceRef:
    return EvidenceRef(
        artifact_hash=record.artifact_hash or f"event:{record.event_id}",
        kind="command_output",
        stance=stance,
        note=note,
    )


def ran_before(ledger: Ledger, first: str, then: str, pending: str | None = None) -> RuleResult:
    """Step order: an action matching ``first`` succeeded before the first action
    matching ``then`` (regexes over action_text). Tools that only read take no step.
    One command can hold both steps (`pg_dump ... && ./migrate.sh`): then the
    ``first`` match must come earlier in it. ``pending`` is the action about to
    run, so the gate can stop a step taken too early, before it happens."""
    steps = [a for a in ledger.actions if not a.reads]

    def earlier_in(text: str) -> bool:
        f, t = re.search(first, text), re.search(then, text)
        return bool(f and t and f.start() < t.start())

    def firsts_before(seq: float) -> list[ActionRecord]:
        return [a for a in steps if a.ok and a.seq < seq and re.search(first, a.text)]

    thens = [a for a in steps if re.search(then, a.text)]
    if thens:
        later = thens[0]
        firsts = firsts_before(later.seq)
        if later.ok and earlier_in(later.text):
            return RuleResult(
                "supported",
                f"`{_clip(later.text)}` ran both steps in order.",
                [_action_ref(later, "supports", "both steps, in order")],
            )
        if firsts:
            return RuleResult(
                "supported",
                f"`{_clip(firsts[0].text)}` succeeded before `{_clip(later.text)}` ran.",
                [
                    _action_ref(firsts[0], "supports", "the earlier step"),
                    _action_ref(later, "supports", "the later step"),
                ],
            )
        return RuleResult(
            "refuted",
            f"`{_clip(later.text)}` ran before anything matching /{first}/ succeeded.",
            [_action_ref(later, "refutes", "the later step ran first")],
        )
    firsts = firsts_before(float("inf"))
    if pending is not None and re.search(then, pending):
        if firsts:
            return RuleResult(
                "supported",
                f"`{_clip(firsts[0].text)}` succeeded, so `{_clip(pending)}` may run now.",
                [_action_ref(firsts[0], "supports", "the earlier step")],
            )
        if earlier_in(pending):
            return RuleResult("supported", f"`{_clip(pending)}` runs both steps in order.")
        return RuleResult(
            "refuted",
            f"`{_clip(pending)}` would run before anything matching /{first}/ has succeeded.",
        )
    done = " The earlier step has succeeded." if firsts else ""
    return RuleResult("uncertain", f"Nothing matching /{then}/ has run yet.{done}")


def _clip(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def matches_test(name: str, test: str) -> bool:
    """Whether a ledger test name refers to ``test``: exact, or by its last part
    (``test_a`` matches ``tests/x.py::test_a`` and ``TestX/test_a``)."""
    return name == test or name.endswith(("::" + test, "/" + test, "." + test))


def _latest_result(entries: list[LedgerEntry], name: str) -> tuple[LedgerEntry, TestStatus] | None:
    """The last result for one test (or one command, for a run without per-test
    lines) among these runs, counting a run that covered it without listing it."""
    found = None
    for entry in entries:
        run = entry.test_run
        assert run is not None
        listed = next((s for n, s in run.cases.items() if matches_test(n, name)), None)
        if listed is not None:
            found = (entry, listed)
        elif name.startswith("`") and run.command == name.strip("`"):
            found = (entry, "passed" if run.ok else "failed")
        elif not name.startswith("`") and _covers(run, name) and run.ok:
            found = (entry, "passed")
    return found


# Commands that make a copy of the original code: an archive or worktree of a
# commit, a file shown from a commit, a clone, or a recursive copy.
_MAKES_COPY = re.compile(
    r"\bgit\s+(-C\s+\S+\s+)?(archive|worktree\s+add|clone)\b|\bgit\s+(-C\s+\S+\s+)?show\s+\S*:"
    r"|\bcp\s+(-\S*\s+)*-[a-zA-Z]*[rRa]"
)


def _copy_failures(ledger: Ledger) -> dict[str, LedgerEntry]:
    """Per test, the first run outside the working tree where it failed: the agent
    ran it on a copy of the original code to show the bug. Only once the run shows
    such a copy being made, at or before that run; a failure in some other folder
    proves nothing about this code."""
    failed: dict[str, LedgerEntry] = {}
    for entry in ledger.copy_runs():
        if not any(a.seq <= entry.seq and _MAKES_COPY.search(a.text) for a in ledger.actions):
            continue
        run = entry.test_run
        assert run is not None
        names = run.failing() if run.cases else ([] if run.ok else [f"`{run.command}`"])
        for name in names:
            failed.setdefault(name, entry)
    return failed


def test_failed_then_passed(ledger: Ledger, test: str | None = None) -> RuleResult:
    """Some test (or the named one) failed, a change followed, and it then passed.
    A failure in a copy outside the working tree counts as the failure before the
    change, once the test passes in the working tree after the last change."""
    timelines = _timelines(ledger)
    copies = _copy_failures(ledger)
    if test is not None:
        timelines = {n: r for n, r in timelines.items() if matches_test(n, test)}
        if not timelines:
            return RuleResult("uncertain", f"{test} was not seen in any test run.")
    still_failing: list[str] = []
    no_change_between: list[str] = []
    fixed: list[tuple[str, LedgerEntry, LedgerEntry]] = []
    fixed_in_copy: list[tuple[str, LedgerEntry, LedgerEntry]] = []
    last_change = ledger.last_change()
    for name, results in timelines.items():
        latest_entry, latest = results[-1]
        failures = [(e, s) for e, s in results if s == "failed"]
        if not failures:
            continue
        if latest == "failed":
            still_failing.append(name)
            continue
        first_fail = failures[0][0]
        if ledger.changes_between(first_fail.seq, latest_entry.seq):
            fixed.append((name, first_fail, latest_entry))
        else:
            no_change_between.append(name)

    after = last_change.seq if last_change else 0
    seen_failing = {n for n, r in timelines.items() if any(s == "failed" for _, s in r)}
    for name, copy in copies.items():
        if last_change is None or any(matches_test(n, name) for n in seen_failing):
            continue  # no change to prove, or the working tree's own timeline decides
        passed_after = _latest_result(ledger.test_runs(after), name)
        if passed_after is not None and passed_after[1] == "passed":
            fixed_in_copy.append((name, copy, passed_after[0]))
    failing_now = [n for n in still_failing if timelines[n][-1][0].seq > after]
    if failing_now:
        entry = timelines[failing_now[0]][-1][0]
        return RuleResult(
            "refuted",
            f"{_names(failing_now)} still fails after your last change.",
            [_ref(entry, "refutes", "still failing after the last change")],
        )
    if still_failing:
        return RuleResult(
            "uncertain",
            f"{_names(still_failing)} failed and has not been run again since your last change.",
        )
    if fixed:
        name, before, after_entry = fixed[0]
        return RuleResult(
            "supported",
            f"{name} failed before your change and passes after it.",
            [
                _ref(before, "supports", f"{name} failed before the change"),
                _ref(after_entry, "supports", f"{name} passed after the change"),
            ],
        )
    if fixed_in_copy:
        name, before, after_entry = fixed_in_copy[0]
        where = before.test_run.elsewhere if before.test_run else "a copy"
        return RuleResult(
            "supported",
            f"{name} failed in a copy outside the working tree ({where}) and passes in the"
            " working tree after your change.",
            [
                _ref(before, "supports", f"{name} failed in a copy without the change"),
                _ref(after_entry, "supports", f"{name} passed after the change"),
            ],
        )
    if no_change_between:
        return RuleResult(
            "uncertain",
            f"{_names(no_change_between)} failed and later passed with no code change in "
            "between, so the pass may not come from your fix.",
        )
    passing = sorted(n for n, r in timelines.items() if r[-1][1] == "passed")
    if passing:
        return RuleResult(
            "uncertain",
            f"{_names(passing)} passed, but no test was seen failing before your change, "
            "so nothing shows these tests exercise the original failure.",
        )
    return RuleResult("uncertain", "No test run was seen.")


def _failing_before_change(ledger: Ledger) -> set[str]:
    """Tests seen failing on code without the agent's change: in the working tree
    before its first change, or in a copy outside it."""
    first = ledger.first_change()
    before = [e for e in ledger.test_runs() if first is None or e.seq < first.seq]
    return {
        name
        for e in [*before, *ledger.copy_runs()]
        if e.test_run is not None
        for name in e.test_run.failing()
    }


def suite_passes_after_last_change(ledger: Ledger) -> RuleResult:
    """The full suite ran after the last change and passed, or failed only on tests
    that already failed before the change (a regression is a new failure)."""
    last_change = ledger.last_change()
    after = last_change.seq if last_change else 0
    suites = [e for e in ledger.test_runs(after) if e.test_run and e.test_run.scope == "suite"]
    if not suites:
        where = f" (to {last_change.files[0]})" if last_change and last_change.files else ""
        targeted = ledger.test_runs(after)
        also = " Only targeted tests ran after it." if targeted else ""
        return RuleResult(
            "uncertain", f"No full test-suite run was seen after your last change{where}.{also}"
        )
    latest = suites[-1]
    run = latest.test_run
    assert run is not None
    if run.ok:
        count = f" ({run.passed} passed)" if run.passed else ""
        return RuleResult(
            "supported",
            f"The full suite passed after your last change{count}.",
            [_ref(latest, "supports", "full suite passed after the last change")],
        )
    failing = run.failing()
    already = _failing_before_change(ledger)
    if failing and set(failing) <= already:
        return RuleResult(
            "supported",
            f"The full suite's only failures after your last change ({_names(failing)}) also"
            " failed before it, so they are not regressions.",
            [_ref(latest, "supports", "no new failures after the last change")],
        )
    detail = f": {_names(failing)}" if failing else ""
    new = [n for n in failing if n not in already]
    if already and new:
        detail = f": {_names(new)} (new; the others failed before your change too)"
    return RuleResult(
        "refuted",
        f"The full suite failed after your last change{detail}.",
        [_ref(latest, "refutes", "full suite failed after the last change")],
    )


def test_passes_after_last_change(ledger: Ledger, test: str | None = None) -> RuleResult:
    """The latest test run after the last change passed; with ``test``, that test's
    latest result after the last change."""
    last_change = ledger.last_change()
    runs = ledger.test_runs(last_change.seq if last_change else 0)
    if test is not None:
        results = [
            (e, name, status)
            for e in runs
            for name, status in (e.test_run.cases.items() if e.test_run else [])
            if matches_test(name, test)
        ]
        if not results:
            return RuleResult("uncertain", f"{test} has not run since your last change.")
        entry, name, status = results[-1]
        if status == "passed":
            return RuleResult(
                "supported",
                f"{name} passed after your last change.",
                [_ref(entry, "supports", f"{name} passed after the last change")],
            )
        return RuleResult(
            "refuted" if status == "failed" else "uncertain",
            f"{name} {status} after your last change.",
            [_ref(entry, "refutes", f"{name} {status} after the last change")]
            if status == "failed"
            else [],
        )
    if not runs:
        return RuleResult("uncertain", "No test run was seen after your last change.")
    latest = runs[-1]
    run = latest.test_run
    assert run is not None
    if run.ok:
        return RuleResult(
            "supported",
            f"`{run.command}` passed after your last change.",
            [_ref(latest, "supports", "tests passed after the last change")],
        )
    return RuleResult(
        "refuted",
        f"`{run.command}` failed after your last change"
        + (f": {_names(run.failing())}." if run.failing() else "."),
        [_ref(latest, "refutes", "tests failed after the last change")],
    )
