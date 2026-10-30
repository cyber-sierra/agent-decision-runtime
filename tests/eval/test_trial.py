from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from adr.eval import regression
from adr.eval.agent import AgentRequest
from adr.eval.arms import ARMS
from adr.eval.runner import EvalSettings, RunResult
from adr.eval.tasks import discover
from adr.policy.learner import trial
from adr.policy.store import DEFAULT_POLICY_PATH
from tests.eval.conftest import FakeAgent, apply_fix
from tests.eval.test_regression import UPLOAD, _recorded, _weaker


def _candidate(tmp_path: Path) -> Path:
    raw = yaml.safe_load(DEFAULT_POLICY_PATH.read_text())
    raw["version"], raw["parent"] = "7-ctest", "7"
    raw["guardrails"]["max_blocks_per_run"] = 9  # any real change
    path = tmp_path / "candidate.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def _setup(tmp_path: Path, short_tmp: Path, agent: FakeAgent) -> trial.TrialSetup:
    return trial.TrialSetup(
        agent=agent,
        settings=EvalSettings(
            out=tmp_path / "unused.jsonl",
            plugin_dir=Path("/plugin"),
            model="test-model",
            workspace_root=short_tmp,
        ),
        arm=ARMS["gate"],
        learn_dir=tmp_path / "learn",
    )


def _fixes_under(candidate: Path) -> FakeAgent:
    """An agent that fixes its task only when ADR runs the candidate policy."""

    def behave(request: AgentRequest) -> None:
        if request.env.get("ADR_POLICY") == str(candidate):
            apply_fix(_task(request), request.workdir)

    return FakeAgent(behave)


def _task(request: AgentRequest) -> str:
    return "pagination" if (request.workdir / "app" / "paging.py").exists() else "async_upload"


def _policies(agent: FakeAgent) -> list[str]:
    return [r.env.get("ADR_POLICY", "") for r in agent.requests]


def _run(task: str, passed: bool, cost: float | None = 1.0) -> RunResult:
    return RunResult(
        task=task,
        arm="gate",
        seed=1,
        run_id=task,
        started_at="x",
        oracle_passed=passed,
        agent_cost_usd=cost,
    )


def test_bootstrap_and_compare() -> None:
    assert trial.bootstrap([1, 1, 1]) == (1.0, 1.0)
    lo, hi = trial.bootstrap([1, 0, 0, -1, 1, 0, 1, 0, 0, 0])
    assert lo < 0.2 < hi
    candidate = [_run("a", True), _run("b", True), _run("c", False)]
    parent = [_run("a", False), _run("b", True), _run("d", True)]  # d is unpaired
    c = trial.compare("tuning", candidate, parent)
    assert (c.pairs, c.candidate_passed, c.parent_passed, c.delta) == (3 - 1, 2, 1, 0.5)
    assert c.candidate_cost == c.parent_cost == 1.0 and trial.improved(c)


def test_the_gate_names_every_failed_bar() -> None:
    ok = trial.Comparison("validation", 30, 20, 10, 1 / 3, (0.1, 0.5), 0.1, 0.1, 1.0, 1.0)
    assert trial.gate(ok, trial.Bounds()) == []
    bad = trial.Comparison("validation", 30, 11, 10, 1 / 30, (-0.1, 0.2), 0.3, 0.1, 1.5, 1.0)
    reasons = trial.gate(bad, trial.Bounds())
    assert len(reasons) == 3
    assert "not above 0" in reasons[0] and "false interventions" in reasons[1]
    assert "1.50x" in reasons[2]
    unknown = trial.Comparison("validation", 30, 20, 10, 1 / 3, (0.1, 0.5), 0.1, 0.1, None, 1.0)
    assert trial.gate(unknown, trial.Bounds()) == ["cost per run is unknown for some runs"]
    # Tuning also counts as many passes with fewer false interventions.
    assert trial.improved(trial.Comparison("tuning", 5, 3, 3, 0.0, (0, 0), 0.0, 0.4, 1, 1))


def test_a_better_candidate_is_adopted_and_the_parent_runs_are_reused(
    tmp_path: Path, short_tmp: Path
) -> None:
    candidate = _candidate(tmp_path)
    agent = _fixes_under(candidate)
    setup = _setup(tmp_path, short_tmp, agent)
    tuning, validation = discover("coding", ["async_upload"]), discover("coding", ["pagination"])
    report = trial.try_candidate(candidate, DEFAULT_POLICY_PATH, [], tuning, validation, setup)

    assert report.decision == "adopt" and report.reasons == []
    assert report.tuning is not None and report.tuning.delta == 1.0
    assert report.validation is not None and report.validation.interval == (1.0, 1.0)
    assert _policies(agent) == [str(DEFAULT_POLICY_PATH), str(candidate)] * 2
    saved = json.loads((tmp_path / "learn" / "trials").glob("*/report.json").__next__().read_text())
    assert saved["decision"] == "adopt" and saved["candidate"].startswith("7-ctest@")

    # Another candidate against the same parent: the parent's runs come from the cache.
    agent.requests.clear()
    trial.try_candidate(candidate, DEFAULT_POLICY_PATH, [], tuning, validation, setup)
    assert str(DEFAULT_POLICY_PATH) not in _policies(agent)


def test_no_improvement_on_tuning_stops_before_validation(tmp_path: Path, short_tmp: Path) -> None:
    candidate = _candidate(tmp_path)
    agent = FakeAgent()  # fails under both policies
    report = trial.try_candidate(
        candidate,
        DEFAULT_POLICY_PATH,
        [],
        discover("coding", ["async_upload"]),
        discover("coding", ["pagination"]),
        _setup(tmp_path, short_tmp, agent),
    )
    assert report.decision == "reject" and report.validation is None
    assert report.reasons[0].startswith("no improvement on tuning: 0 vs 0 of 1 passed")
    assert len(agent.requests) == 2  # no validation runs


def test_a_regression_rejects_before_any_agent_run(tmp_path: Path, short_tmp: Path) -> None:
    cases = regression.extract(_recorded(tmp_path, UPLOAD, passed=False))
    agent = FakeAgent()
    report = trial.try_candidate(
        _weaker(tmp_path),
        DEFAULT_POLICY_PATH,
        cases,
        discover("coding", ["async_upload"]),
        discover("coding", ["pagination"]),
        _setup(tmp_path, short_tmp, agent),
    )
    assert report.decision == "reject" and report.regressed == [cases[0].id]
    assert report.reasons == ["regressed on 1 regression case(s)"] and agent.requests == []


def test_adr_learn_try_checks_its_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from adr.cli import main

    base = ["learn", "try", str(_candidate(tmp_path)), "--project", str(tmp_path)]
    assert main([*base, "--tuning", "coding", "--validation", "coding"]) == 2  # no --cases
    assert main([*base, "--cases", str(tmp_path), "--arm", "off"]) == 2
    assert main(["learn", "try", str(tmp_path / "missing.yaml"), "--cases", str(tmp_path)]) == 2
    assert "doesn't run ADR" in capsys.readouterr().err
