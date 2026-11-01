"""Template claims exist only where their evidence can. Found live: a browser task
with no code and no test suite was blocked three times on "no test run was seen
after your last change", a claim about a change that was never made."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import adr.verify.applicability as applicability
from adr.runtime import Runtime
from adr.verify.applicability import Applicability
from adr.verify.deterministic.ledger import Ledger
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session
from tests.verify.test_rules import _post

PUSH = {
    "checkpoint": "pre_action",
    "action": {"tool": "Bash", "args": {"command": "git push"}, "side_effect_class": "external"},
}


def _session(runtime: Runtime, tmp_path: Path) -> Session:
    s = Session(runtime, FakeModel({"claims": []}), tmp_path)
    s.start()
    return s


def _required_templates(s: Session) -> set[str]:
    return {
        c["claim_id"].split("/", 1)[1]
        for c in s.rt.store.latest_claims("s")
        if json.loads(c["claim_json"])["required"] and "/agent/" not in c["claim_id"]
    }


def _applicability(s: Session) -> list[str]:
    return [c["result"] for c in s.rt.store.checks_for_run("s") if c["tier"] == "applicability"]


def _with_tests(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_up.py").write_text("def test_finishes():\n    pass\n")


def test_a_task_with_nothing_to_test_has_no_template_claims(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = _session(runtime, tmp_path)
    assert _required_templates(s) == set()
    reasons = _applicability(s)
    assert len(reasons) == 3 and all(r.startswith("not applicable yet: ") for r in reasons)
    assert any("no test suite was found in the workdir" in r for r in reasons)
    # Nothing blocks: not a risky action, and not the stop.
    assert s.send(PUSH).decision == "allow"
    stop = s.stop("Done.")
    assert stop.decision == "allow" and stop.feedback is None


def test_actions_outside_the_workdir_never_bring_code_claims_in(
    runtime: Runtime, tmp_path: Path
) -> None:
    # The browser demo: requests to a shop, a cookie jar and notes in a scratch
    # folder. None is a change to the project, and there are no tests to run.
    s = _session(runtime, tmp_path)
    scratch = "/private/tmp/claude-501/scratch"
    s.bash(f"curl -s -c {scratch}/jar -X POST -d 'user=alice' http://127.0.0.1:8765/login", "ok", 0)
    s.send(
        {
            "checkpoint": "post_action",
            "action": {
                "tool": "Write",
                "args": {"file_path": f"{scratch}/notes.txt"},
                "target_paths": [f"{scratch}/notes.txt"],
            },
            "result": {"exit_code": 0, "files_changed": [f"{scratch}/notes.txt"]},
        }
    )
    assert s.send(PUSH).decision == "allow"
    assert s.stop("Order 1001 placed.").decision == "allow"
    assert _required_templates(s) == set()
    assert not any(r.startswith("applies") for r in _applicability(s))


def test_a_change_without_a_test_suite_adds_no_code_claims(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = _session(runtime, tmp_path)
    s.edit("notes.txt", "hello\n")
    assert _required_templates(s) == set()
    assert s.stop("Done.").decision == "allow"


def test_a_change_in_a_workdir_with_tests_brings_the_claims_in(
    runtime: Runtime, tmp_path: Path
) -> None:
    _with_tests(tmp_path)
    s = _session(runtime, tmp_path)
    assert _required_templates(s) == set()  # nothing changed yet
    s.edit("app/upload.py", "status = 'processing'\n")
    assert _required_templates(s) == {
        "original_failure_reproduced_then_passes",
        "existing_tests_still_pass",
    }
    assert any(r.startswith("applies: ") for r in _applicability(s))
    v = s.stop("Fixed.")
    assert v.decision == "block"
    assert v.feedback is not None and v.feedback.startswith("Claim: The original failure")
    # And a risky action is held to them from here on.
    assert s.send(PUSH).decision != "allow"


def test_a_test_run_proves_a_suite_exists(runtime: Runtime, tmp_path: Path) -> None:
    s = _session(runtime, tmp_path)  # no test files in the workdir
    s.edit("app/upload.py", "status = 'processing'\n")
    assert _required_templates(s) == set()
    s.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n1 passed in 0.1s", 0)
    assert "existing_tests_still_pass" in _required_templates(s)


def test_a_scripted_change_the_log_cant_see_counts_at_the_stop(
    runtime: Runtime, tmp_path: Path
) -> None:
    _with_tests(tmp_path)
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.email=a@b",
            "-c",
            "user.name=a",
            "commit",
            "-qm",
            "i",
        ],
        check=True,
        capture_output=True,
    )
    s = _session(runtime, tmp_path)
    (tmp_path / "app").mkdir()
    (tmp_path / "app/upload.py").write_text("status = 'processing'\n")  # no Edit event
    assert s.send(PUSH).decision == "allow"  # the gate has no time for git status
    v = s.stop("Done.")  # the stop does
    assert v.decision == "block" and "no_tests_disabled" not in (v.feedback or "")
    assert "original_failure_reproduced_then_passes" in _required_templates(s)
    assert "no_tests_disabled" in _required_templates(s)  # git history, a suite and a change


def test_conditions_are_ruled_out_only_on_positive_evidence(tmp_path: Path) -> None:
    ledger = Ledger()
    unknown = Applicability()
    # No workdir known: nothing rules a suite out. History and changes are facts.
    assert unknown.unmet(["test_suite"], ledger, None, None) == []
    assert unknown.unmet(["git_history", "files_changed"], ledger, None, None) == [
        "git_history",
        "files_changed",
    ]
    assert Applicability().unmet(["git_history"], ledger, tmp_path, "abc123") == []
    empty = Applicability()
    assert empty.unmet(["test_suite"], ledger, tmp_path, None) == ["test_suite"]
    _with_tests(tmp_path)
    ledger.add(_post("Edit", files=[str(tmp_path / "a.py")]), None)  # a change: rescan
    assert empty.unmet(["test_suite"], ledger, tmp_path, None) == []


def test_the_workdir_is_scanned_again_only_after_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans: list[Path] = []
    monkeypatch.setattr(applicability, "_has_test_files", lambda w: scans.append(w) or False)
    ledger, state = Ledger(), Applicability()
    for _ in range(3):
        state.unmet(["test_suite"], ledger, tmp_path, None)
    assert len(scans) == 1
    ledger.add(_post("Edit", files=[str(tmp_path / "a.py")]), None)
    state.unmet(["test_suite"], ledger, tmp_path, None)
    state.unmet(["test_suite"], ledger, tmp_path, None)
    assert len(scans) == 2
