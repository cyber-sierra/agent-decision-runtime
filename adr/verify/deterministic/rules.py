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
    matching ``then`` (regexes over action_text). ``pending`` is the action about to
    run, so the gate can stop a step taken too early, before it happens."""
    thens = [a for a in ledger.actions if re.search(then, a.text)]
    upto = thens[0].seq if thens else None
    firsts = [
        a
        for a in ledger.actions
        if a.ok and re.search(first, a.text) and (upto is None or a.seq < upto)
    ]
    if thens:
        if firsts:
            return RuleResult(
                "supported",
                f"`{_clip(firsts[0].text)}` succeeded before `{_clip(thens[0].text)}` ran.",
                [
                    _action_ref(firsts[0], "supports", "the earlier step"),
                    _action_ref(thens[0], "supports", "the later step"),
                ],
            )
        return RuleResult(
            "refuted",
            f"`{_clip(thens[0].text)}` ran before anything matching /{first}/ succeeded.",
            [_action_ref(thens[0], "refutes", "the later step ran first")],
        )
    if pending is not None and re.search(then, pending):
        if firsts:
            return RuleResult(
                "supported",
                f"`{_clip(firsts[0].text)}` succeeded, so `{_clip(pending)}` may run now.",
                [_action_ref(firsts[0], "supports", "the earlier step")],
            )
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


def test_failed_then_passed(ledger: Ledger, test: str | None = None) -> RuleResult:
    """Some test (or the named one) failed, a change followed, and it then passed."""
    timelines = _timelines(ledger)
    if test is not None:
        timelines = {n: r for n, r in timelines.items() if matches_test(n, test)}
        if not timelines:
            return RuleResult("uncertain", f"{test} was not seen in any test run.")
    still_failing: list[str] = []
    no_change_between: list[str] = []
    fixed: list[tuple[str, LedgerEntry, LedgerEntry]] = []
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

    last_change = ledger.last_change()
    after = last_change.seq if last_change else 0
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


def suite_passes_after_last_change(ledger: Ledger) -> RuleResult:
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
    detail = f": {_names(failing)}" if failing else ""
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
