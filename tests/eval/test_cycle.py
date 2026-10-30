from __future__ import annotations

import json
from pathlib import Path

import pytest

from adr.eval.agent import AgentRequest
from adr.eval.tasks import discover
from adr.policy.learner import cycle
from adr.policy.learner.mine import mine
from adr.policy.store import DEFAULT_POLICY_PATH
from adr.verify.gateway import FakeModel, ModelError
from tests.eval.conftest import FakeAgent, apply_fix
from tests.eval.test_regression import UPLOAD, _recorded
from tests.eval.test_trial import _setup, _task
from tests.policy.test_propose import GOOD


def _candidate_fixes() -> FakeAgent:
    """Fixes its task only under a proposed policy, so every candidate wins."""

    def behave(request: AgentRequest) -> None:
        if "proposals" in request.env.get("ADR_POLICY", ""):
            apply_fix(_task(request), request.workdir)

    return FakeAgent(behave)


def _run(
    tmp_path: Path, short_tmp: Path, agent: FakeAgent, model: FakeModel, **kw: object
) -> cycle.CycleReport:
    results = [_recorded(tmp_path, UPLOAD, passed=True)]  # a false intervention, and more
    return cycle.run_cycle(
        results,
        tmp_path / "cases",
        DEFAULT_POLICY_PATH,
        model,
        _setup(tmp_path, short_tmp, agent),
        discover("coding", ["async_upload"]),
        discover("coding", ["pagination"]),
        **kw,  # type: ignore[arg-type]
    )


def test_a_cycle_proposes_tries_and_names_winners_without_keeping(
    tmp_path: Path, short_tmp: Path
) -> None:
    report = _run(
        tmp_path, short_tmp, _candidate_fixes(), FakeModel(GOOD), cap_usd=10.0, candidates=1
    )
    [entry] = report.entries
    assert entry.outcome == "adopt" and entry.pattern.startswith("false_intervention")
    assert report.winners == [entry.candidate]
    assert report.new_cases == report.cases == 1  # the passed run's false alarm
    assert report.spent_usd == 1.0  # four agent runs at $0.25; the fake model is free
    assert DEFAULT_POLICY_PATH.read_text().count("with any test runner") == 0  # nothing kept
    saved = json.loads(next((tmp_path / "learn" / "cycles").glob("*.json")).read_text())
    assert saved["entries"][0]["outcome"] == "adopt"
    text = cycle.render(report)
    assert f"adr learn keep {entry.candidate}" in text and "$1.00 of $10.00" in text


def test_the_spend_cap_stops_the_cycle(tmp_path: Path, short_tmp: Path) -> None:
    agent = _candidate_fixes()
    report = _run(tmp_path, short_tmp, agent, FakeModel(GOOD, GOOD), cap_usd=0.4, candidates=2)
    first, second = report.entries
    assert first.outcome == "stopped at cap" and first.candidate is not None
    assert first.reasons == ["spend reached the $0.40 cap"]
    assert second.outcome == "stopped at cap" and second.candidate is None  # never proposed
    assert len(agent.requests) == 2 and report.spent_usd == 0.5  # stops one run past the cap
    assert report.winners == []


def test_a_pattern_without_a_usable_proposal_is_skipped(tmp_path: Path, short_tmp: Path) -> None:
    results = [_recorded(tmp_path, UPLOAD, passed=True)]
    assert len(mine(results)) >= 2
    model = FakeModel(ModelError("down"), GOOD)
    report = _run(tmp_path, short_tmp, _candidate_fixes(), model, cap_usd=10.0, candidates=2)
    first, second = report.entries
    assert first.outcome == "no proposal" and "the model failed" in first.reasons[0]
    assert second.outcome == "adopt"


def test_adr_learn_run_needs_a_cap(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from adr.cli import main

    results = tmp_path / "results.jsonl"
    results.write_text(_recorded(tmp_path, UPLOAD, passed=True).model_dump_json() + "\n")
    base = [
        "learn",
        "run",
        str(results),
        "--cases",
        str(tmp_path / "cases"),
        "--project",
        str(tmp_path),
    ]
    assert main(base) == 2
    assert main([*base, "--max-spend-usd", "0"]) == 2
    assert "--max-spend-usd is required" in capsys.readouterr().err
