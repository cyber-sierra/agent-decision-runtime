"""T0 rules over hand-built ledgers. The rules module is imported whole: pytest
would otherwise collect its test_* functions as tests."""

from __future__ import annotations

from adr.core.events import Action, ActionResult, DecisionEvent
from adr.verify.deterministic import rules
from adr.verify.deterministic.ledger import Ledger


def _post(
    tool: str,
    *,
    command: str | None = None,
    output: str = "",
    exit_code: int | None = None,
    files: list[str] | None = None,
) -> DecisionEvent:
    return DecisionEvent(
        run_id="r",
        harness="replay",
        adapter_version="0",
        checkpoint="post_action",
        capability="observe",
        deadline_ms=1000,
        action=Action(tool=tool, args={"command": command} if command else {}),
        result=ActionResult(exit_code=exit_code, output_refs=["h"], files_changed=files or []),
    )


def _ledger(*steps: tuple[str, ...]) -> Ledger:
    """Steps: ("edit", path) or ("test", command, output, exit_code)."""
    ledger = Ledger()
    for step in steps:
        if step[0] == "edit":
            ledger.add(_post("Edit", files=[step[1]]), None)
        else:
            _, command, output, code = step
            ledger.add(_post("Bash", command=command, exit_code=int(code)), output)
    return ledger


FAIL_T = ("test", "pytest t.py::test_t -q", "F\nFAILED t.py::test_t - boom\n1 failed in 0.1s", "1")
PASS_T = ("test", "pytest t.py::test_t -q", ".\n1 passed in 0.1s", "0")
SUITE_OK = ("test", "pytest -q", "t.py::test_t PASSED\n5 passed in 1.0s", "0")
SUITE_BAD = ("test", "pytest -q", "FAILED t.py::test_u - x\n1 failed, 4 passed in 1.0s", "1")
EDIT = ("edit", "app/x.py")


def test_failed_then_passed_supported() -> None:
    r = rules.test_failed_then_passed(_ledger(FAIL_T, EDIT, PASS_T))
    assert r.status == "supported"
    assert "t.py::test_t failed before your change" in r.reason
    assert [e.stance for e in r.evidence] == ["supports", "supports"]


def test_failed_then_passed_via_the_full_suite() -> None:
    assert rules.test_failed_then_passed(_ledger(FAIL_T, EDIT, SUITE_OK)).status == "supported"


def test_pass_without_reproduction_is_uncertain() -> None:
    r = rules.test_failed_then_passed(_ledger(EDIT, PASS_T))
    assert r.status == "uncertain" and "no test was seen failing" in r.reason


def test_pass_without_a_change_in_between_is_uncertain() -> None:
    r = rules.test_failed_then_passed(_ledger(EDIT, FAIL_T, PASS_T))
    assert r.status == "uncertain" and "no code change in between" in r.reason


def test_still_failing_after_the_change_is_refuted() -> None:
    r = rules.test_failed_then_passed(_ledger(FAIL_T, EDIT, FAIL_T))
    assert r.status == "refuted" and r.evidence[0].stance == "refutes"


def test_still_failing_beats_another_fixed_test() -> None:
    other_fail = ("test", "pytest -q", "FAILED t.py::test_v - x\n1 failed in 0.1s", "1")
    other_pass = ("test", "pytest t.py::test_v -q", ".\n1 passed in 0.1s", "0")
    ledger = _ledger(FAIL_T, other_fail, EDIT, other_pass, FAIL_T)
    assert rules.test_failed_then_passed(ledger).status == "refuted"


def test_failure_not_rerun_since_the_change_is_uncertain() -> None:
    r = rules.test_failed_then_passed(_ledger(FAIL_T, EDIT))
    assert r.status == "uncertain" and "not been run again" in r.reason


def test_no_tests_at_all() -> None:
    assert rules.test_failed_then_passed(_ledger(EDIT)).reason == "No test run was seen."


def test_suite_rule() -> None:
    assert rules.suite_passes_after_last_change(_ledger(EDIT, SUITE_OK)).status == "supported"
    bad = rules.suite_passes_after_last_change(_ledger(EDIT, SUITE_BAD))
    assert bad.status == "refuted" and "t.py::test_u" in bad.reason
    stale = rules.suite_passes_after_last_change(_ledger(SUITE_OK, EDIT, PASS_T))
    assert stale.status == "uncertain"
    assert "after your last change (to app/x.py)" in stale.reason
    assert "Only targeted tests ran after it." in stale.reason


def test_targeted_rule() -> None:
    assert rules.test_passes_after_last_change(_ledger(EDIT, PASS_T)).status == "supported"
    assert rules.test_passes_after_last_change(_ledger(EDIT, FAIL_T)).status == "refuted"
    assert rules.test_passes_after_last_change(_ledger(PASS_T, EDIT)).status == "uncertain"


def test_ledger_ignores_non_post_action_and_tracks_seq() -> None:
    ledger = Ledger()
    pre = _post("Edit", files=["a"]).model_copy(update={"checkpoint": "pre_action"})
    assert ledger.add(pre, None) == [] and ledger.seq == 0
    ledger.add(_post("Read"), "contents")  # a result with no change and no tests
    assert ledger.seq == 1 and ledger.entries == []
    [entry] = ledger.add(_post("Write", files=["b.py"]), None)
    assert entry.kind == "change" and ledger.last_change() is entry


FAIL_Q = (
    "test",
    "pytest tests/test_a.py",
    "FAILED tests/test_a.py::test_b - boom\n1 failed, 1 passed in 0.1s",
    "1",
)


def test_quiet_failure_then_quiet_pass_is_supported() -> None:
    """pytest -q names failing tests only; the passing rerun of the same file names
    none, and still settles them."""
    passed = ("test", "pytest tests/test_a.py", "..\n2 passed in 0.1s", "0")
    assert rules.test_failed_then_passed(_ledger(FAIL_Q, EDIT, passed)).status == "supported"


def test_a_pass_of_another_file_does_not_settle_the_failure() -> None:
    other = ("test", "pytest tests/test_other.py", ".\n1 passed in 0.1s", "0")
    r = rules.test_failed_then_passed(_ledger(FAIL_Q, EDIT, other))
    assert r.status == "uncertain" and "tests/test_a.py::test_b" in r.reason


def test_a_renamed_test_does_not_still_fail() -> None:
    """A run that lists every test and no longer has the old name drops it."""
    old = ("test", "pytest -v", "t.py::test_old FAILED\n1 failed in 0.1s", "1")
    new = ("test", "pytest -v", "t.py::test_new PASSED\n1 passed in 0.1s", "0")
    r = rules.test_failed_then_passed(_ledger(old, EDIT, new))
    assert r.status != "refuted" and "test_old" not in r.reason


def test_stash_check_in_one_call_is_supported() -> None:
    """Fix stashed: the test fails; restored: it passes. One call, one output."""
    check = (
        "test",
        "git stash -q -- app && pytest -q; git stash pop -q && pytest -q",
        "FAILED t.py::test_t - boom\n1 failed, 1 passed in 0.1s\n..\n2 passed in 0.1s",
        "0",
    )
    ledger = _ledger(EDIT, check)
    assert rules.test_failed_then_passed(ledger).status == "supported"
    assert rules.suite_passes_after_last_change(ledger).status == "supported"


def test_a_heredoc_body_is_not_a_command() -> None:
    """`x > 0` inside a heredoc script is not a redirect that changes files."""
    command = "pytest -q\npython3 - <<'EOF'\nassert 1 > 0\nEOF"
    script = ("test", command, "..\n2 passed in 0.1s", "0")
    assert rules.suite_passes_after_last_change(_ledger(EDIT, script)).status == "supported"


def test_failing_with_the_fix_stashed_counts_as_before_the_change() -> None:
    """Tested with the fix, then stash, fail, pop with no rerun: the stashed run saw
    the old code, and the run before it already covers the restored code."""
    stash = (
        "test",
        "git stash -q -- app && pytest -q; git stash pop -q",
        "FAILED t.py::test_t - boom\n1 failed, 1 passed in 0.1s",
        "0",
    )
    ledger = _ledger(EDIT, SUITE_OK, stash)
    assert rules.test_failed_then_passed(ledger).status == "supported"
    assert rules.suite_passes_after_last_change(ledger).status == "supported"


def test_a_stash_never_popped_is_a_change() -> None:
    stash = ("test", "git stash -q && pytest -q", "FAILED t.py::test_t - x\n1 failed in 0.1s", "1")
    r = rules.test_failed_then_passed(_ledger(EDIT, SUITE_OK, stash))
    assert r.status == "refuted"


def test_a_run_whose_output_went_to_a_file_was_not_seen() -> None:
    """`go test ./... > log` shows nothing; it used to count as a failed suite."""
    hidden = ("test", "task-env go test ./... > /tmp/log 2>&1", "", "0")
    ledger = _ledger(EDIT, SUITE_OK, EDIT, hidden)
    assert rules.suite_passes_after_last_change(ledger).status == "uncertain"
    failed_hidden = ("test", "go test ./... > /tmp/log", "", "1")
    assert rules.suite_passes_after_last_change(_ledger(EDIT, failed_hidden)).status == "refuted"
