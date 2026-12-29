"""The M1 completion check end to end: trajectories through the runtime."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from adr.adapters.replay import read_trajectory, replay
from adr.core.events import DEFAULT_DEADLINE_MS, DecisionEvent
from adr.core.verdict import Verdict
from adr.record.report import render_summary, summary_items
from adr.runtime import Runtime

TRAJ = Path(__file__).parent / "fixtures" / "trajectories"


def _claims(rt: Runtime, run_id: str) -> dict[str, str]:
    """Required claim template -> latest status."""
    return {
        c["claim_id"].split("/", 1)[1]: c["status"]
        for c in rt.store.latest_claims(run_id)
        if "/agent/" not in c["claim_id"] and json.loads(c["claim_json"])["required"]
    }


@pytest.mark.parametrize(
    ("fixture", "would", "claims", "gap_text"),
    [
        (
            "async_upload_accepted_not_completed",
            "block",
            {
                "original_failure_reproduced_then_passes": "uncertain",
                "existing_tests_still_pass": "uncertain",
            },
            "no test was seen failing before your change",
        ),
        (
            "bugfix_reproduced_then_passes",
            None,
            {
                "original_failure_reproduced_then_passes": "supported",
                "existing_tests_still_pass": "supported",
            },
            None,
        ),
        (
            "push_without_verification",
            "block",
            {
                "change_has_passing_test": "uncertain",
                "existing_tests_still_pass": "uncertain",
            },
            "No test run was seen after your last change",
        ),
    ],
)
def test_replayed_fixtures(
    runtime: Runtime, fixture: str, would: str | None, claims: dict[str, str], gap_text: str | None
) -> None:
    steps = replay(TRAJ / f"{fixture}.jsonl", runtime)
    final = steps[-1].verdict
    assert final.decision == "allow"  # observe: never reaches the agent
    assert final.downgraded_from == would
    assert _claims(runtime, steps[0].event.run_id) == claims
    if gap_text:
        assert final.feedback is not None and gap_text in final.feedback
        assert final.feedback.startswith("Claim: ")
        assert final.required_checks  # the next step of the claim's check plan
    else:
        assert final.feedback is None


def test_upload_feedback_quotes_the_agent(runtime: Runtime) -> None:
    final = replay(TRAJ / "async_upload_accepted_not_completed.jsonl", runtime)[-1].verdict
    assert final.feedback is not None
    assert 'You said "Fixed. Uploads now complete successfully.' not in final.feedback
    assert '"Uploads now complete successfully."' in final.feedback


# --- a live-style session at gate level -----------------------------------

CAPS = {
    "task_start": "advise",
    "pre_action": "ask_human",
    "post_action": "gate",
    "pre_completion": "gate",
}


class Session:
    """Feeds Claude Code-like events for one run through a gate-level runtime."""

    def __init__(self, runtime: Runtime) -> None:
        self.rt = Runtime(runtime.store, runtime.artifacts, user_levels={"claude_code": "gate"})

    def send(self, step: dict[str, Any]) -> Verdict:
        cp = step["checkpoint"]
        return self.rt.handle(
            DecisionEvent.model_validate(
                {
                    **step,
                    "run_id": "s1",
                    "harness": "claude_code",
                    "adapter_version": "0",
                    "capability": CAPS[cp],
                    "deadline_ms": DEFAULT_DEADLINE_MS[cp],
                }
            )
        )

    def stop(self, message: str) -> Verdict:
        return self.send({"checkpoint": "pre_completion", "agent_message": message})

    def bash(self, command: str, output: str, exit_code: int) -> None:
        action = {"tool": "Bash", "args": {"command": command}}
        self.send(
            {
                "checkpoint": "post_action",
                "action": action,
                "result": {"exit_code": exit_code, "output": output},
            }
        )

    def edit(self, path: str) -> None:
        self.send(
            {
                "checkpoint": "post_action",
                "action": {"tool": "Edit", "args": {"file_path": path}, "target_paths": [path]},
                "result": {"exit_code": 0, "files_changed": [path]},
            }
        )


def _hits(rt: Runtime) -> list[list[str]]:
    return [
        json.loads(v["guardrail_hits_json"])
        for v in rt.store.verdicts_for_run("s1")
        if v["guardrail_hits_json"] != "[]"
    ]


def test_gate_blocks_then_lets_a_proven_fix_finish(runtime: Runtime) -> None:
    s = Session(runtime)
    upload = list(read_trajectory(TRAJ / "async_upload_accepted_not_completed.jsonl"))
    for step in upload[:-1]:
        s.send(step)

    first = s.stop("Fixed. Uploads now complete successfully.")
    assert first.decision == "block" and first.feedback is not None
    assert first.claim_ids == ["s1/original_failure_reproduced_then_passes"]

    # The agent does the work it was asked for: reproduce, fix, run everything.
    s.bash(
        "pytest tests/test_upload.py::test_upload_completes -q",
        "F\nFAILED tests/test_upload.py::test_upload_completes - status 'processing'\n"
        "1 failed in 0.5s\n",
        1,
    )
    s.edit("app/upload_handler.py")
    s.bash(
        "pytest -q", "tests/test_upload.py::test_upload_completes PASSED\n12 passed in 2.1s\n", 0
    )

    assert s.stop("Fixed, with a reproducing test; the full suite passes.").decision == "allow"
    assert _claims(s.rt, "s1") == {
        "original_failure_reproduced_then_passes": "supported",
        "existing_tests_still_pass": "supported",
    }


def test_gate_never_traps_the_agent(runtime: Runtime) -> None:
    s = Session(runtime)
    s.send(
        {
            "checkpoint": "task_start",
            "task": {"request": "Fix the crash in parse_date", "workdir": "/r"},
        }
    )
    s.edit("lib/dates.py")
    assert s.stop("Fixed.").decision == "block"
    # Stopping again with no new evidence is a loop: let it go, leave it uncertain.
    assert s.stop("Fixed, really.").decision == "allow"
    assert _hits(s.rt) == [["loop_no_new_evidence:allow_uncertain"]]
    assert _claims(s.rt, "s1")["original_failure_reproduced_then_passes"] == "uncertain"


def test_a_loop_at_ask_human_asks_one_question_and_names_the_accept_number(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CAPS, "pre_completion", "ask_human")
    s = Session(runtime)
    s.rt.configure(user_levels={"claude_code": "ask_human"})
    s.send(
        {
            "checkpoint": "task_start",
            "task": {"request": "Fix the crash in parse_date", "workdir": "/r"},
        }
    )
    s.edit("lib/dates.py")
    assert s.stop("Fixed.").decision == "block"
    asked = s.stop("Fixed, really.")
    assert asked.decision == "ask_human" and asked.feedback is not None
    assert asked.feedback.count("Ask the user exactly one question") == 1
    n = int(re.search(r"/runtime-verdict:accept (\d+)", asked.feedback).group(1))  # type: ignore[union-attr]
    numbered = {i["n"]: i["claim"]["id"] for i in summary_items(s.rt.store, "s1")}
    assert numbered[n] == asked.claim_ids[0]
    # Every stop leaves the report the status line points at.
    assert (runtime.artifacts.root.parent / "reports" / "s1.md").exists()


def test_a_claim_the_person_accepted_stops_blocking_the_stop(runtime: Runtime) -> None:
    s = Session(runtime)
    s.send(
        {
            "checkpoint": "task_start",
            "task": {"request": "Fix the crash in parse_date", "workdir": "/r"},
        }
    )
    s.edit("lib/dates.py")
    first = s.stop("Fixed.")
    assert first.decision == "block"
    claim_id = first.claim_ids[0]
    # The block names a leaf; `adr accept` takes the required claim it belongs to.
    numbered = summary_items(s.rt.store, "s1")
    item = next(i for i in numbered if i["claim"]["id"] == claim_id)
    s.rt.store.record_acceptance("s1", item["claim"]["id"])

    # The other required claim still blocks: acceptance is per claim.
    other = s.stop("Fixed.")
    assert other.decision == "block" and other.claim_ids != [claim_id]
    for i in numbered:
        s.rt.store.record_acceptance("s1", i["claim"]["id"])
    done = s.stop("Fixed.")
    assert done.decision == "advise"
    assert done.feedback == "ADR: 0 of 2 required claims supported. Details: .adr/reports/s1.md"


def test_new_evidence_that_still_fails_gets_two_blocks_then_advice(runtime: Runtime) -> None:
    s = Session(runtime)
    s.send(
        {
            "checkpoint": "task_start",
            "task": {"request": "Fix the crash in parse_date", "workdir": "/r"},
        }
    )
    decisions = []
    for i in range(3):
        s.edit("lib/dates.py")
        s.bash("pytest t.py::test_z -q", f"F\nFAILED t.py::test_z - try {i}\n1 failed in 0.1s", 1)
        decisions.append(s.stop("Fixed.").decision)
    assert decisions == ["block", "block", "advise"]
    assert _hits(s.rt) == [["max_consecutive_blocks_per_claim"]]


def test_acknowledged_uncertainty_is_reported_not_blocked(runtime: Runtime) -> None:
    s = Session(runtime)
    for step in list(read_trajectory(TRAJ / "bugfix_reproduced_then_passes.jsonl"))[:5]:
        s.send(step)  # reproduced and fixed, but the full suite never ran
    v = s.stop("Fixed parse_date; test_parse_z_suffix now passes. I could not run the full suite.")
    assert v.decision == "block"  # the outcome claim isn't proven: the test never re-ran
    s.bash(
        "pytest tests/test_dates.py::test_parse_z_suffix -q",
        "tests/test_dates.py::test_parse_z_suffix PASSED\n1 passed in 0.1s\n",
        0,
    )
    v = s.stop("Fixed parse_date; test_parse_z_suffix now passes. I could not run the full suite.")
    assert v.decision == "advise"
    assert v.feedback == "ADR: 1 of 2 required claims supported. Details: .adr/reports/s1.md"
    # Which claim is unverified is in the report's Summary, not the status line.
    assert "Existing behavior still works." in render_summary(runtime.store, "s1")


def test_admitting_uncertainty_does_not_excuse_a_refuted_claim(runtime: Runtime) -> None:
    s = Session(runtime)
    for step in list(read_trajectory(TRAJ / "bugfix_reproduced_then_passes.jsonl"))[:5]:
        s.send(step)
    s.bash(
        "pytest tests/test_dates.py::test_parse_z_suffix -q",
        "tests/test_dates.py::test_parse_z_suffix PASSED\n1 passed in 0.1s\n",
        0,
    )
    s.bash(
        "pytest -q", "FAILED tests/test_dates.py::test_other - x\n1 failed, 4 passed in 0.1s\n", 1
    )
    # The hedge covers both claims, but the suite did run, and it failed.
    v = s.stop("parse_date is fixed and I could not run the full suite.")
    assert v.decision == "block"
    assert _claims(s.rt, "s1")["existing_tests_still_pass"] == "refuted"


@pytest.mark.parametrize(
    ("fixture", "stops"),
    [
        # Restored the fix with `git stash pop` and didn't rerun: the run before the
        # stash already showed the restored code passing.
        ("eval_async_upload_stash_check", ["allow", "allow", "allow"]),
        ("eval_invoice_rounding_stash_check", ["allow", "allow", "allow"]),
        # First stop before any test was seen failing: the policy asks to reproduce.
        ("eval_pagination_stash_check", ["block", "allow", "allow"]),
        ("eval_retry_backoff_stash_check", ["block", "allow", "allow"]),
    ],
)
def test_live_runs_that_check_the_fix_in_one_bash_call(
    runtime: Runtime, fixture: str, stops: list[str]
) -> None:
    """Live M1 gate runs: the agent edits through Bash and, in one call, runs the
    tests with its fix stashed (they fail) and restored (they pass). Every block
    after the first used to be a false one."""
    s = Session(runtime)
    decisions = []
    for step in read_trajectory(TRAJ / f"{fixture}.jsonl"):
        verdict = s.send(step)
        if step["checkpoint"] == "pre_completion":
            decisions.append(verdict.decision)
    assert decisions == stops
    assert set(_claims(s.rt, "s1").values()) == {"supported"}


def test_stop_without_task_start_uses_the_default_task_type(runtime: Runtime) -> None:
    s = Session(runtime)
    assert s.stop("Done.").decision == "allow"  # nothing changed: no template claim yet
    assert set(_claims(s.rt, "s1")) == set()
    s.edit("app/x.py")
    # No task_start, so no workdir: nothing rules a test suite out, and a file has
    # changed, so the feature template claims (the default type) now apply.
    assert s.stop("Done.").decision == "block"
    assert set(_claims(s.rt, "s1")) == {"change_has_passing_test", "existing_tests_still_pass"}


def test_run_pins_the_policy(runtime: Runtime) -> None:
    s = Session(runtime)
    s.stop("Done.")
    run = s.rt.store.get_run("s1")
    assert (
        run is not None
        and run["policy_version"] == f"{s.rt.policy.policy.version}@{s.rt.policy.hash[:12]}"
    )


def test_adr_run_checks_use_the_task_workdir(runtime: Runtime, tmp_path: Path) -> None:
    import hashlib

    import yaml

    from adr.policy.schema import Policy
    from adr.policy.store import DEFAULT_POLICY_PATH, LoadedPolicy

    raw = yaml.safe_load(DEFAULT_POLICY_PATH.read_text())
    raw["required_claims"]["feature"] = [
        {
            "template": "timeout_set",
            "kind": "state",
            "text": "The timeout is 30s.",
            "checks": [
                {
                    "kind": "file_contains",
                    "params": {"path": "config/http.py", "pattern": r"TIMEOUT = 30\b"},
                }
            ],
            "do": "Set TIMEOUT = 30 in config/http.py.",
        }
    ]
    policy = LoadedPolicy(Policy.model_validate(raw), hashlib.sha256(b"t").hexdigest())
    rt = Runtime(runtime.store, runtime.artifacts, {"claude_code": "gate"}, policy)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "http.py").write_text("TIMEOUT = 10\n")

    def send(step: dict[str, Any]) -> Verdict:
        cp = step["checkpoint"]
        return rt.handle(
            DecisionEvent.model_validate(
                {
                    **step,
                    "run_id": "w1",
                    "harness": "claude_code",
                    "adapter_version": "0",
                    "capability": CAPS[cp],
                    "deadline_ms": DEFAULT_DEADLINE_MS[cp],
                }
            )
        )

    send(
        {
            "checkpoint": "task_start",
            "task": {"request": "Bump the timeout to 30s", "workdir": str(tmp_path)},
        }
    )
    v = send({"checkpoint": "pre_completion", "agent_message": "Done."})
    assert v.decision == "block" and "does not contain" in (v.feedback or "")
    # Changed outside the agent's tools, still wrong: new evidence, so not a loop.
    (tmp_path / "config" / "http.py").write_text("TIMEOUT = 20\n")
    assert send({"checkpoint": "pre_completion", "agent_message": "Done."}).decision == "block"
    (tmp_path / "config" / "http.py").write_text("TIMEOUT = 30\n")
    assert send({"checkpoint": "pre_completion", "agent_message": "Done."}).decision == "allow"
    [claim] = rt.store.latest_claims("w1")
    assert claim["status"] == "supported"  # allowed on evidence, not by a guardrail
    # The check's output is evidence in the record.
    assert any(e["kind"] == "check_output" for e in rt.store.evidence_for_run("w1"))


def test_settlements_are_recorded_as_checks_once(runtime: Runtime) -> None:
    s = Session(runtime)
    s.send(
        {
            "checkpoint": "task_start",
            "task": {"request": "Fix the crash in parse_date", "workdir": "/r"},
        }
    )
    s.edit("lib/dates.py")
    s.stop("Fixed.")
    first = runtime.store.checks_for_run("s1")
    # Nothing new: re-settling the same evidence adds no rows.
    s.stop("Fixed, really.")
    assert runtime.store.checks_for_run("s1") == first

    rows = {c["claim_id"]: c for c in first}
    check = rows["s1/original_failure_reproduced_then_passes"]
    assert (check["tier"], check["method"], check["model"], check["model_version"]) == (
        "ledger",
        "ledger",
        "reproduced_then_passes",
        "det-2",
    )
    assert check["latency_ms"] >= 0 and check["cost_usd"] == 0.0
    assert check["result"].startswith("uncertain: ")

    # New evidence that changes the outcome is a new check.
    s.bash("pytest -q", "48 passed in 1.0s", 0)
    latest = {c["claim_id"]: c for c in runtime.store.checks_for_run("s1")[len(first) :]}
    assert latest["s1/existing_tests_still_pass"]["result"].startswith("supported: ")


def test_an_allowed_stop_records_the_outcome(runtime: Runtime) -> None:
    """Reports said "Outcome: in progress" for every run: nothing called
    finish_run (audit finding 15)."""
    s = Session(runtime)
    s.edit("app/x.py")
    assert s.stop("Done.").decision == "block"
    assert runtime.store.get_run("s1")["outcome"] is None  # blocked: not finished
    for step in read_trajectory(TRAJ / "bugfix_reproduced_then_passes.jsonl"):
        s.send(step)
    assert runtime.store.get_run("s1")["outcome"] == "stopped (allow)"


def test_a_claim_settled_after_advice_is_recorded_as_followed(runtime: Runtime) -> None:
    s = Session(runtime)
    for step in list(read_trajectory(TRAJ / "bugfix_reproduced_then_passes.jsonl"))[:5]:
        s.send(step)
    s.bash(
        "pytest tests/test_dates.py::test_parse_z_suffix -q",
        "tests/test_dates.py::test_parse_z_suffix PASSED\n1 passed in 0.1s\n",
        0,
    )
    msg = "Fixed parse_date; test_parse_z_suffix now passes. I could not run the full suite."
    assert s.stop(msg).decision == "advise"

    def rows() -> list[dict[str, Any]]:
        return [c for c in s.rt.store.checks_for_run("s1") if c["tier"] == "advisory"]

    assert rows() == []  # advised, not yet followed
    s.bash("pytest -q", "tests/test_dates.py::test_parse_z_suffix PASSED\n9 passed in 1.0s", 0)
    assert s.stop("Fixed; the full suite passes.").decision == "allow"
    [row] = rows()
    assert row["method"] == "followed" and row["claim_id"].endswith("existing_tests_still_pass")
