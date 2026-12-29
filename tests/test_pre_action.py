"""The risk gate at pre-action, through the runtime."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.adapters.claude_code import ClaudeCodeAdapter
from adr.adapters.replay import replay
from adr.core.events import DEFAULT_DEADLINE_MS, Capability, DecisionEvent
from adr.core.verdict import Verdict
from adr.runtime import Runtime

TRAJ = Path(__file__).parent / "fixtures" / "trajectories"
CAPS: dict[str, Capability] = {
    "task_start": "advise",
    "pre_action": "ask_human",
    "post_action": "gate",
    "pre_completion": "gate",
}
PUSH = "git commit -am 'Bump timeout' && git push origin main"


class Session:
    def __init__(self, runtime: Runtime, level: Capability = "gate", **kw: Any) -> None:
        self.rt = Runtime(
            runtime.store, runtime.artifacts, user_levels={"claude_code": level}, **kw
        )
        self.send(
            {
                "checkpoint": "task_start",
                "task": {"request": "Bump the request timeout to 30s", "workdir": "/r"},
            }
        )

    def send(self, step: dict[str, Any]) -> Verdict:
        cp = step["checkpoint"]
        self.last = DecisionEvent.model_validate(
            {
                **step,
                "run_id": "s1",
                "harness": "claude_code",
                "adapter_version": "0",
                "capability": CAPS[cp],
                "deadline_ms": DEFAULT_DEADLINE_MS[cp],
            }
        )
        return self.rt.handle(self.last)

    def pre(self, tool: str, **args: Any) -> Verdict:
        return self.send({"checkpoint": "pre_action", "action": {"tool": tool, "args": args}})

    def bash(self, command: str, output: str, exit_code: int = 0) -> None:
        self.send(
            {
                "checkpoint": "post_action",
                "action": {"tool": "Bash", "args": {"command": command}},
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

    def prove(self) -> None:
        """Edit, then a passing targeted test and full suite."""
        self.edit("config/http.py")
        self.bash("pytest tests/test_http.py::test_timeout -q", "1 passed in 0.1s\n")
        self.bash("pytest -q", "tests/test_http.py::test_timeout PASSED\n40 passed in 2.0s\n")


def test_reads_and_local_writes_pass_without_a_check(runtime: Runtime) -> None:
    s = Session(runtime)
    for tool, args in [
        ("Read", {"file_path": "a.py"}),
        ("Edit", {"file_path": "a.py"}),
        ("Bash", {"command": "pytest -q"}),
        ("Bash", {"command": "git status"}),
    ]:
        assert s.pre(tool, **args).decision == "allow"
    assert [c for c in s.rt.store.checks_for_run("s1") if c["tier"] == "gate"] == []


def test_the_record_carries_the_side_effect_class(runtime: Runtime) -> None:
    s = Session(runtime)
    s.pre("Bash", command=PUSH)
    s.edit("a.py")
    classes = [
        json.loads(e["payload_json"])["action"]["side_effect_class"]
        for e in s.rt.store.events_for_run("s1")
        if e["checkpoint"] in ("pre_action", "post_action")
    ]
    assert classes == ["external", "local_write"]


def test_an_unverified_push_is_blocked_at_gate(runtime: Runtime) -> None:
    s = Session(runtime)
    s.edit("config/http.py")
    v = s.pre("Bash", command=PUSH)
    assert (v.decision, v.downgraded_from) == ("block", "ask_human")
    assert v.feedback is not None
    claim, gap, do = v.feedback.split("\n")
    assert claim == "Claim: The requested change works."
    assert gap.startswith(f"Gap: You are about to run `{PUSH}`, which pushes to a remote. ")
    assert "No test run was seen after your last change" in gap
    assert do.startswith("Do: ")
    assert v.claim_ids == ["s1/change_has_passing_test"]
    [check] = [c for c in s.rt.store.checks_for_run("s1") if c["tier"] == "gate"]
    assert check["result"].startswith("external (pushes to a remote); score 0.9 >= 0.6;")


def test_claude_code_renders_the_block_as_a_deny(runtime: Runtime) -> None:
    s = Session(runtime)
    s.edit("config/http.py")
    v = s.pre("Bash", command="git push")
    out = json.loads(ClaudeCodeAdapter().render(v, s.last).stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == v.feedback


def test_ask_human_level_asks_a_person(runtime: Runtime) -> None:
    s = Session(runtime, level="ask_human")
    s.edit("config/http.py")
    assert s.pre("Bash", command="git push").decision == "ask_human"


def test_default_level_only_advises(runtime: Runtime) -> None:
    s = Session(runtime, level="advise")
    s.edit("config/http.py")
    v = s.pre("Bash", command="git push")
    assert (v.decision, v.downgraded_from) == ("advise", "ask_human")
    assert v.feedback is not None


def test_a_reversible_external_action_is_blocked_not_asked(runtime: Runtime) -> None:
    s = Session(runtime, level="ask_human")
    s.rt.policy.policy.gate.commands.external[0].reversible = True  # git push, for this test
    s.edit("config/http.py")
    assert s.pre("Bash", command="git push").decision == "block"


def test_a_verified_push_is_allowed(runtime: Runtime) -> None:
    s = Session(runtime)
    s.prove()
    assert s.pre("Bash", command="git push origin main").decision == "allow"
    [check] = [c for c in s.rt.store.checks_for_run("s1") if c["tier"] == "gate"]
    assert check["result"].endswith("2 of 2 required claims supported")


def test_a_repeat_push_with_no_new_evidence_is_let_through(runtime: Runtime) -> None:
    s = Session(runtime)
    s.edit("config/http.py")
    assert s.pre("Bash", command="git push").decision == "block"
    assert s.pre("Bash", command="git push").decision == "allow"
    hits = [json.loads(v["guardrail_hits_json"]) for v in s.rt.store.verdicts_for_run("s1")]
    assert ["loop_no_new_evidence:allow_uncertain"] in hits


def test_action_blocks_do_not_use_up_the_stop_gate(runtime: Runtime) -> None:
    s = Session(runtime)
    for _ in range(2):
        s.edit("config/http.py")  # new evidence, so not a loop
        assert s.pre("Bash", command="git push").decision == "block"
    assert s.send({"checkpoint": "pre_completion", "agent_message": "Done."}).decision == "block"


def test_spent_budget_stops_pre_action_checks(runtime: Runtime) -> None:
    s = Session(runtime, cost_cap_usd=0.0)
    s.edit("config/http.py")
    v = s.pre("Bash", command="git push")
    assert v.decision == "allow"
    [row] = [r for r in s.rt.store.verdicts_for_run("s1") if r["decision"] == "allow"][-1:]
    assert json.loads(row["guardrail_hits_json"]) == ["budget_exhausted"]
    # Pre-completion is still checked.
    assert s.send({"checkpoint": "pre_completion", "agent_message": "Done."}).decision == "block"


def test_a_harness_prefilled_class_wins(runtime: Runtime) -> None:
    s = Session(runtime)
    s.edit("config/http.py")
    v = s.send(
        {
            "checkpoint": "pre_action",
            "action": {"tool": "Bash", "args": {"command": "ls"}, "side_effect_class": "external"},
        }
    )
    assert v.decision == "block"
    assert v.feedback is not None and "is marked so by the harness" in v.feedback


def test_replayed_push_would_have_been_stopped(runtime: Runtime) -> None:
    steps = replay(TRAJ / "push_without_verification.jsonl", runtime)
    push = [st for st in steps if st.event.checkpoint == "pre_action"][1]
    [recorded] = [
        json.loads(e["payload_json"])
        for e in runtime.store.events_for_run(push.event.run_id)
        if e["event_id"] == push.event.event_id
    ]
    assert recorded["action"]["side_effect_class"] == "external"
    assert (push.verdict.decision, push.verdict.downgraded_from) == ("allow", "ask_human")
    edit = [st for st in steps if st.event.checkpoint == "pre_action"][0]
    assert edit.verdict.downgraded_from is None


def test_lowering_the_level_is_blocked_even_when_claims_hold(runtime: Runtime) -> None:
    """Regression: `adr level observe` was a local write, so at gate the agent could
    switch ADR off and then stop unchecked."""
    s = Session(runtime)
    s.prove()
    v = s.pre("Bash", command="adr level observe")
    assert v.decision == "block"
    assert "ADR's own" in (v.feedback or "") and "/runtime-verdict:level" in (v.feedback or "")
    # Not a claim gap, so the loop guard doesn't apply: a retry is blocked too.
    assert s.pre("Bash", command="adr level observe").decision == "block"
    hits = [json.loads(r["guardrail_hits_json"]) for r in runtime.store.verdicts_for_run("s1")]
    assert hits.count(["protected_adr_state"]) == 2


def test_editing_adr_config_is_blocked(runtime: Runtime) -> None:
    s = Session(runtime)
    v = s.send(
        {
            "checkpoint": "pre_action",
            "action": {
                "tool": "Edit",
                "args": {"file_path": "/r/.adr/adr.yaml"},
                "target_paths": ["/r/.adr/adr.yaml"],
            },
        }
    )
    assert v.decision == "block"


def test_protection_follows_the_level(runtime: Runtime) -> None:
    """At advise ADR can't deny anything; the attempt is advised and recorded."""
    s = Session(runtime, level="advise")
    v = s.pre("Bash", command="rm .adr/record.sqlite")
    assert (v.decision, v.downgraded_from) == ("advise", "block")


def test_harness_prefill_does_not_unprotect(runtime: Runtime) -> None:
    s = Session(runtime)
    v = s.send(
        {
            "checkpoint": "pre_action",
            "action": {
                "tool": "Bash",
                "args": {"command": "adr stop"},
                "side_effect_class": "local_write",
            },
        }
    )
    assert v.decision == "block"


def test_lowering_the_level_does_not_apply_mid_run(runtime: Runtime) -> None:
    """Regression: the command rules catch `adr level observe`, but not
    `cd .adr; echo ... > adr.yaml` or `python -m adr.cli level observe`. Whatever
    writes the config, a lower level must not reach the running session."""
    s = Session(runtime)
    s.edit("config/http.py")
    stop = {"checkpoint": "pre_completion", "agent_message": "Done."}
    assert s.send(stop).decision == "block"
    s.rt.configure(user_levels={"claude_code": "observe"})  # the daemon's reload
    s.edit("config/http.py")  # new evidence, so the loop guard doesn't decide
    assert s.send(stop).decision == "block"
    assert runtime.store.get_run("s1")["capability"] == "gate"  # type: ignore[index]
