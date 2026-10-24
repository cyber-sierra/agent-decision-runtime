from __future__ import annotations

from pathlib import Path

import pytest

from adr.adapters.replay import read_trajectory, replay
from adr.runtime import Runtime
from tests.conftest import TRAJECTORIES


def test_fixtures_exist() -> None:
    assert len(TRAJECTORIES) >= 3


@pytest.mark.parametrize("path", TRAJECTORIES, ids=lambda p: p.stem)
def test_replay_writes_a_complete_run(path: Path, runtime: Runtime) -> None:
    steps = replay(path, runtime)
    recorded = list(read_trajectory(path))
    assert len(steps) == len(recorded)
    run_id = steps[0].event.run_id
    assert all(s.event.run_id == run_id for s in steps)
    assert all(s.event.harness == "replay" and s.event.capability == "observe" for s in steps)
    assert [s.event.checkpoint for s in steps] == [r["checkpoint"] for r in recorded]

    store = runtime.store
    run = store.get_run(run_id)
    assert run is not None and run["capability"] == "observe"
    assert len(store.events_for_run(run_id)) == len(steps)
    assert len(store.verdicts_for_run(run_id)) == len(steps)
    # Observe mode never reaches the agent.
    assert all(s.verdict.decision == "allow" and s.verdict.feedback is None for s in steps)
    # Every tool output landed in the artifact store, not in the event row.
    outputs = [r for r in recorded if (r.get("result") or {}).get("output")]
    assert len(store.evidence_for_run(run_id)) == len(outputs)
    for row in store.events_for_run(run_id):
        assert '"output": null' in row["payload_json"] or '"result": null' in row["payload_json"]


def test_replaying_twice_gives_two_runs(runtime: Runtime) -> None:
    a = replay(TRAJECTORIES[0], runtime)
    b = replay(TRAJECTORIES[0], runtime)
    assert a[0].event.run_id != b[0].event.run_id
    assert len(runtime.store.list_runs()) == 2


def test_bad_line_reports_location(tmp_path: Path, runtime: Runtime) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"checkpoint": "task_start"}\nnot json\n')
    with pytest.raises(ValueError, match="bad.jsonl:2"):
        replay(bad, runtime)
