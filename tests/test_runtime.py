from __future__ import annotations

import json
from pathlib import Path

from adr.core.events import ActionResult, Capability, DecisionEvent
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.runtime import Runtime

HOOKS = Path(__file__).parent / "fixtures" / "hooks" / "claude_code"
# The session every Claude Code hook fixture belongs to.
RUN = json.loads((HOOKS / "user_prompt_submit.json").read_text())["session_id"]


def _event(**kw: object) -> DecisionEvent:
    return DecisionEvent.model_validate(
        {
            "run_id": "r1",
            "harness": "claude_code",
            "adapter_version": "0",
            "checkpoint": "pre_completion",
            "capability": "gate",
            "deadline_ms": 60000,
            **kw,
        }
    )


class BlockingRuntime(Runtime):
    def _decide(
        self, event: DecisionEvent, run: RunState, raw_output: str | None, level: Capability
    ) -> tuple[Verdict, list[str]]:
        verdict = Verdict(
            decision="block", feedback="Claim: c\nGap: g\nDo: d", record_id="x" + event.event_id
        )
        return verdict, []


def test_pre_action_is_allowed_and_recorded(runtime: Runtime) -> None:
    v = runtime.handle(_event(checkpoint="pre_action"))
    assert v.decision == "allow"
    assert runtime.store.verdicts_for_run("r1")[0]["record_id"] == v.record_id


def test_default_level_is_advise(runtime: Runtime) -> None:
    rt = BlockingRuntime(runtime.store, runtime.artifacts)
    v = rt.handle(_event())
    assert (v.decision, v.downgraded_from) == ("advise", "block")
    assert v.feedback is not None
    assert runtime.store.get_run("r1")["capability"] == "advise"  # type: ignore[index]


def test_gate_is_opt_in(runtime: Runtime) -> None:
    rt = BlockingRuntime(runtime.store, runtime.artifacts, user_levels={"claude_code": "gate"})
    assert rt.handle(_event()).decision == "block"


def test_checkpoint_capability_caps_the_run_level(runtime: Runtime) -> None:
    rt = BlockingRuntime(runtime.store, runtime.artifacts, user_levels={"claude_code": "gate"})
    # The first event is task_start (advise-only); it must not cap later checkpoints.
    assert rt.handle(_event(checkpoint="task_start", capability="advise")).decision == "advise"
    assert rt.handle(_event()).decision == "block"
    assert runtime.store.get_run("r1")["capability"] == "gate"  # type: ignore[index]


def test_user_level_is_capped_by_the_harness(runtime: Runtime) -> None:
    rt = Runtime(runtime.store, runtime.artifacts, user_levels={"replay": "gate"})
    rt.handle(_event(run_id="rr", harness="replay", capability="observe", checkpoint="pre_action"))
    assert runtime.store.get_run("rr")["capability"] == "observe"  # type: ignore[index]


def test_output_moves_to_artifacts(runtime: Runtime) -> None:
    runtime.handle(_event(checkpoint="post_action", result=ActionResult(output="1 passed")))
    [ev] = runtime.store.events_for_run("r1")
    payload = json.loads(ev["payload_json"])
    assert payload["result"]["output"] is None
    [digest] = payload["result"]["output_refs"]
    assert runtime.artifacts.get_text(digest) == "1 passed"
    assert runtime.store.evidence_for_run("r1")[0]["artifact_hash"] == digest


def test_ingest_spool(runtime: Runtime, tmp_path: Path) -> None:
    spool = tmp_path / "spool.jsonl"
    delivered = _event()
    runtime.handle(delivered)  # reached the daemon, but the hook timed out anyway
    entries = [
        {
            "harness": "claude_code",
            "checkpoint": "pre_action",
            "reason": "daemon_not_running",
            "payload": json.loads((HOOKS / "pre_tool_use.json").read_text()),
        },
        {
            "harness": "claude_code",
            "checkpoint": "pre_completion",
            "reason": "timeout",
            "event": delivered.model_dump(mode="json"),
        },
        {
            "harness": "claude_code",
            "checkpoint": "pre_action",
            "reason": "bad_payload",
            "payload": None,
        },
    ]
    spool.write_text("".join(json.dumps(e) + "\n" for e in entries))
    assert runtime.ingest_spool(spool) == 3
    assert not spool.exists()
    assert runtime.ingest_spool(spool) == 0

    assert len(runtime.store.events_for_run(RUN)) == 1
    assert [u["reason"] for u in runtime.store.unchecked_for_run(RUN)] == ["daemon_not_running"]
    # The delivered event is not duplicated; it only gains an unchecked note.
    assert len(runtime.store.events_for_run("r1")) == 1
    assert [u["reason"] for u in runtime.store.unchecked_for_run("r1")] == ["timeout"]
    assert len(runtime.store.unchecked_for_run("unknown")) == 1


def test_status(runtime: Runtime) -> None:
    assert runtime.status("nope") is None
    runtime.handle(_event(checkpoint="pre_action"))
    status = runtime.status("r1")
    assert status is not None
    assert status["events"] == 1 and status["verdicts"] == {"allow": 1}
