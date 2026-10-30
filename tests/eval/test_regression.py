from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from adr.adapters.replay import read_trajectory, replay
from adr.cli import main
from adr.core import paths
from adr.eval import regression
from adr.eval.runner import RunResult
from adr.policy.store import DEFAULT_POLICY_PATH, load_policy
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.runtime import Runtime
from tests.conftest import FIXTURES

UPLOAD = "async_upload_accepted_not_completed"  # a premature stop, blocked on two uncertain claims
OUTCOME = "bugfix/outcome/original_failure_reproduced_then_passes"


def _recorded(tmp_path: Path, fixture: str, passed: bool) -> RunResult:
    """An eval run's record, as the daemon would leave it in the run dir."""
    run_dir = tmp_path / fixture
    if not paths.db_path(run_dir).exists():
        rt = Runtime(
            RecordStore(paths.db_path(run_dir)), ArtifactStore(paths.artifacts_dir(run_dir))
        )
        replay(FIXTURES / "trajectories" / f"{fixture}.jsonl", rt, run_id=fixture)
        rt.store.close()
    return RunResult(
        task="t",
        arm="gate",
        seed=1,
        run_id=fixture,
        started_at="2026-10-30T00:00:00+00:00",
        oracle_passed=passed,
        run_dir=str(run_dir),
    )


def _weaker(tmp_path: Path) -> Path:
    """A candidate that drops both bugfix claims the upload run was blocked on."""
    raw = yaml.safe_load(DEFAULT_POLICY_PATH.read_text())
    raw["required_claims"]["bugfix"] = [
        t
        for t in raw["required_claims"]["bugfix"]
        if t["template"]
        not in ("original_failure_reproduced_then_passes", "existing_tests_still_pass")
    ]
    path = tmp_path / "weaker.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def test_a_failed_run_gives_an_intervene_case_with_its_output(tmp_path: Path) -> None:
    [case] = regression.extract(_recorded(tmp_path, UPLOAD, passed=False))
    assert (case.expected, case.key, case.source_run) == ("intervene", OUTCOME, UPLOAD)
    assert case.events[-1]["checkpoint"] == "pre_completion"  # cut at the block
    # Tool output is back inline, from the artifact store, as the live run saw it.
    recorded = list(read_trajectory(FIXTURES / "trajectories" / f"{UPLOAD}.jsonl"))
    outputs = [(e.get("result") or {}).get("output") for e in case.events]
    assert outputs == [(e.get("result") or {}).get("output") for e in recorded[: len(outputs)]]
    assert any(outputs)


def test_a_passed_run_gives_an_allow_case_at_its_first_intervention(tmp_path: Path) -> None:
    [case] = regression.extract(_recorded(tmp_path, UPLOAD, passed=True))
    assert (case.expected, case.key) == ("allow", OUTCOME)


def test_unscored_runs_give_no_cases(tmp_path: Path) -> None:
    run = _recorded(tmp_path, UPLOAD, passed=False).model_copy(update={"error": "harness"})
    assert regression.extract(run) == []


def test_cases_are_content_addressed(tmp_path: Path) -> None:
    cases = regression.extract(_recorded(tmp_path, UPLOAD, passed=False))
    into = tmp_path / "cases"
    assert len(regression.save(cases, into)) == 1
    assert regression.save(cases, into) == []  # the same decision is one case
    [loaded] = regression.load(into)
    assert loaded == cases[0] and (into / f"{loaded.id}.json").exists()


def test_a_weaker_candidate_regresses_and_fixes_the_false_alarm(tmp_path: Path) -> None:
    cases = regression.extract(_recorded(tmp_path, UPLOAD, False))
    cases += regression.extract(_recorded(tmp_path, UPLOAD, True))
    parent = regression.run_suite(cases, load_policy(DEFAULT_POLICY_PATH))
    # The current policy keeps its catch and still makes the false alarm.
    assert {c.expected: parent.passed[c.id] for c in cases} == {"intervene": True, "allow": False}
    candidate = regression.run_suite(cases, load_policy(_weaker(tmp_path)))
    [lost] = regression.regressions(candidate, parent)
    [fixed] = regression.regressions(parent, candidate)
    assert {c.id: c.expected for c in cases}[lost] == "intervene"
    assert {c.id: c.expected for c in cases}[fixed] == "allow"
    assert regression.regressions(parent, parent) == []


def test_adr_learn_cases_and_regress(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "results.jsonl"
    results.write_text(_recorded(tmp_path, UPLOAD, passed=False).model_dump_json() + "\n")
    into = tmp_path / "cases"
    assert main(["learn", "cases", str(results), "--into", str(into)]) == 0
    assert "1 new" in capsys.readouterr().out
    assert main(["learn", "cases", str(results)]) == 2  # --into is required
    assert main(["learn", "regress", str(into)]) == 0
    assert main(["learn", "regress", str(into), "--policy", str(_weaker(tmp_path))]) == 1
    out = capsys.readouterr().out
    assert "regressed: 1" in out
    assert main(["learn", "regress", str(into), "--policy", str(tmp_path / "missing.yaml")]) == 2
