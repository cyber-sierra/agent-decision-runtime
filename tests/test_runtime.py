from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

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


def test_ingest_spool_survives_a_bad_line(runtime: Runtime, tmp_path: Path) -> None:
    spool = tmp_path / "spool.jsonl"
    good = {
        "harness": "claude_code",
        "checkpoint": "pre_action",
        "reason": "timeout",
        "payload": None,
    }
    spool.write_text("{not json\n" + json.dumps(good) + "\n")
    assert runtime.ingest_spool(spool) == 2
    assert not spool.exists()
    assert not list(tmp_path.glob("spool.jsonl.*"))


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


class ConcurrencyProbe(Runtime):
    """Measures how many events are inside _decide at once, per run."""

    def __init__(self, *args: Any, barrier: threading.Barrier | None = None, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.barrier = barrier
        self.active: dict[str, int] = {}
        self.peak: dict[str, int] = {}
        self._probe_lock = threading.Lock()

    def _decide(
        self, event: DecisionEvent, run: RunState, raw_output: str | None, level: Capability
    ) -> tuple[Verdict, list[str]]:
        with self._probe_lock:
            self.active[run.run_id] = self.active.get(run.run_id, 0) + 1
            self.peak[run.run_id] = max(self.peak.get(run.run_id, 0), self.active[run.run_id])
        if self.barrier is not None:
            self.barrier.wait(timeout=5)  # only passes if both runs are inside at once
        time.sleep(0.05)
        with self._probe_lock:
            self.active[run.run_id] -= 1
        return Verdict(decision="allow", record_id=event.event_id), []


def _in_threads(fn: Any, args: list[Any]) -> None:
    threads = [threading.Thread(target=fn, args=(a,)) for a in args]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)


def test_events_for_one_run_are_handled_one_at_a_time(runtime: Runtime) -> None:
    """Regression: the daemon handles events in a thread pool, and parallel tool
    calls in one run raced on its ledger, claim graph and block counters."""
    rt = ConcurrencyProbe(runtime.store, runtime.artifacts)
    _in_threads(rt.handle, [_event(checkpoint="post_action") for _ in range(4)])
    assert rt.peak == {"r1": 1}
    assert len(runtime.store.verdicts_for_run("r1")) == 4


def test_different_runs_are_not_serialized(runtime: Runtime) -> None:
    rt = ConcurrencyProbe(runtime.store, runtime.artifacts, barrier=threading.Barrier(2))
    _in_threads(rt.handle, [_event(run_id="a"), _event(run_id="b")])
    assert not rt.barrier.broken  # type: ignore[union-attr]
    assert {
        v["run_id"]
        for v in runtime.store.verdicts_for_run("a") + runtime.store.verdicts_for_run("b")
    } == {"a", "b"}


def test_the_daemon_keeps_a_bounded_number_of_runs(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every session's state stayed in memory for the daemon's life (audit finding 18)."""
    import adr.runtime as rt_module

    monkeypatch.setattr(rt_module, "MAX_RUNS", 3)
    for i in range(5):
        runtime.handle(_event(run_id=f"r{i}"))
    assert list(runtime._runs) == ["r2", "r3", "r4"]
    runtime.handle(_event(run_id="r2"))  # touching a run keeps it
    runtime.handle(_event(run_id="r5"))
    assert list(runtime._runs) == ["r4", "r2", "r5"]


def test_an_observed_stop_that_would_block_says_so(runtime: Runtime) -> None:
    runtime.handle(  # a change nothing has tested: the template claims now apply
        _event(
            run_id="o1",
            capability="observe",
            checkpoint="post_action",
            action={"tool": "Edit", "args": {"file_path": "a.py"}, "target_paths": ["a.py"]},
            result={"exit_code": 0, "files_changed": ["a.py"]},
        )
    )
    runtime.handle(_event(run_id="o1", capability="observe"))
    run = runtime.store.get_run("o1")
    assert run is not None and run["outcome"] == "stopped (allow; would have been block)"


def test_an_evicted_run_keeps_its_spend(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    """Coming back after eviction used to restart spend at $0, resetting the cap."""
    import adr.runtime as rt_module

    monkeypatch.setattr(rt_module, "MAX_RUNS", 2)
    runtime.handle(_event(run_id="a"))
    runtime.store.record_check(
        run_id="a", claim_id="c", tier="T3", method="judge", result="x", cost_usd=0.4
    )
    runtime.handle(_event(run_id="b"))
    runtime.handle(_event(run_id="c"))  # evicts "a"
    assert "a" not in runtime._runs
    runtime.handle(_event(run_id="a"))
    assert runtime._runs["a"].cost_spent_usd == 0.4
