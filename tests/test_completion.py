"""The M1 completion check end to end: trajectories through the runtime."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from adr.adapters.replay import read_trajectory, replay
from adr.core.events import DEFAULT_DEADLINE_MS, DecisionEvent
from adr.core.verdict import Verdict
from adr.runtime import Runtime

TRAJ = Path(__file__).parent / "fixtures" / "trajectories"


def _claims(rt: Runtime, run_id: str) -> dict[str, str]:
    """Required claim template -> latest status."""
    return {
        c["claim_id"].split("/", 1)[1]: c["status"]
        for c in rt.store.latest_claims(run_id)
        if "/agent/" not in c["claim_id"]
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
            {"change_has_passing_test": "uncertain", "existing_tests_still_pass": "uncertain"},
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
    assert v.feedback == (
        "ADR: 1 of 2 required claims supported; left unverified by the "
        "agent: Existing behavior still works."
    )


def test_stop_without_task_start_uses_the_default_task_type(runtime: Runtime) -> None:
    s = Session(runtime)
    v = s.stop("Done.")
    assert v.decision == "block"
    assert set(_claims(s.rt, "s1")) == {"change_has_passing_test", "existing_tests_still_pass"}


def test_run_pins_the_policy(runtime: Runtime) -> None:
    s = Session(runtime)
    s.stop("Done.")
    run = s.rt.store.get_run("s1")
    assert run is not None and run["policy_version"] == f"1@{s.rt.policy.hash[:12]}"
