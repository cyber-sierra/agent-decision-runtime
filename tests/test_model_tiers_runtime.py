"""M2 model tiers through the runtime: recorded with score and packet, advise-only
until calibrated, and stopped by the cost cap."""

from __future__ import annotations

import json
from pathlib import Path

from adr.adapters.replay import read_trajectory
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.runtime import Runtime
from adr.verify.decision_models.llm_fallback import LLMFallback
from adr.verify.gateway import FakeModel, ModelResult

TRAJ = Path(__file__).parent / "fixtures" / "trajectories" / "bugfix_reproduced_then_passes.jsonl"
CLAIM = "reproducing_test_exercises_failure"


class _Priced(FakeModel):
    def __init__(self, probability: float, cost: float | None) -> None:
        super().__init__()
        self.probability, self.cost = probability, cost

    def generate(self, **kw: object) -> ModelResult:  # type: ignore[override]
        self.calls.append(dict(kw))
        return ModelResult({"probability": self.probability}, "fake", 5, 10, 1, self.cost)


def _run(
    tmp_path: Path, model: FakeModel, cap: float | None = None, calibrated: bool = False
) -> Runtime:
    rt = Runtime(
        RecordStore(tmp_path / "r.sqlite"),
        ArtifactStore(tmp_path / "a"),
        user_levels={"replay": "observe"},
        cost_cap_usd=cap,
        decision_model=LLMFallback(model),
        calibrate=(lambda m, v, k, raw: (raw, True, True)) if calibrated else None,
    )
    for step in read_trajectory(TRAJ):
        rt.handle(rt_event(step))
    return rt


def rt_event(step: dict) -> object:
    from adr.adapters.replay import ReplayAdapter

    return ReplayAdapter().translate({**step, "run_id": "run1"}, step["checkpoint"])


def _claim(rt: Runtime) -> dict:
    row = next(c for c in rt.store.latest_claims("run1") if c["claim_id"].endswith(CLAIM))
    return json.loads(row["claim_json"])


def _t2_checks(rt: Runtime) -> list[dict]:
    return [c for c in rt.store.checks_for_run("run1") if c["tier"] == "T2"]


def test_t2_verdict_is_recorded_and_only_advises_uncalibrated(tmp_path: Path) -> None:
    rt = _run(tmp_path, _Priced(0.97, 0.002))
    [check] = _t2_checks(rt)
    assert check["score"] == 0.97 and check["evidence_hash"] and check["cost_usd"] == 0.002
    packet = json.loads(rt.artifacts.get_text(check["evidence_hash"]))
    assert packet["claim_kind"] == "evidence_validity"
    claim = _claim(rt)
    assert claim["status"] == "uncertain" and claim["confidence"] == 0.97
    assert rt._runs["run1"].cost_spent_usd == 0.002


def test_calibrated_t2_settles_the_claim(tmp_path: Path) -> None:
    rt = _run(tmp_path, _Priced(0.98, 0.0), calibrated=True)
    assert _claim(rt)["status"] == "supported"
    assert _claim(rt)["resolved_by"]["method"] == "decision_model"


def test_cost_cap_stops_paid_calls(tmp_path: Path) -> None:
    model = _Priced(0.97, 0.002)
    rt = _run(tmp_path, model, cap=0.0)
    assert model.calls == [] and _t2_checks(rt) == []


def test_unknown_cost_stops_paid_calls_under_a_cap(tmp_path: Path) -> None:
    rt = _run(tmp_path, _Priced(0.6, None), cap=5.0)
    run = rt._runs["run1"]
    assert run.cost_unknown and not run.paid_calls_allowed
    # The free gate keeps checking: the cap is not spent, only unknown.
    assert not run.budget_exhausted


def test_unknown_cost_leaves_the_pre_action_gate_on() -> None:
    from adr.core.session import RunState
    from adr.gate import risk
    from adr.gate.rules import Classification
    from adr.policy.store import load_policy

    run = RunState(
        run_id="r", harness="h", adapter_version="0", capability="gate", cost_cap_usd=5.0
    )
    run.spend(None)
    push = Classification("external", False, "pushes to a remote", "git push")
    assert risk.assess(push, run, load_policy().policy.gate.risk).check


def test_repeated_stops_record_one_verdict(tmp_path: Path) -> None:
    from adr.adapters.replay import ReplayAdapter

    rt = _run(tmp_path, _Priced(0.97, 0.0))
    for _ in range(2):  # stop twice more with nothing new
        rt.handle(
            ReplayAdapter().translate(
                {"checkpoint": "pre_completion", "agent_message": "Done.", "run_id": "run1"},
                "pre_completion",
            )
        )
    assert len(_t2_checks(rt)) == 1
