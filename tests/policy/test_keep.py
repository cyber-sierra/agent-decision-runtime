from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from adr.cli import main
from adr.policy.learner import keep, propose
from adr.policy.store import DEFAULT_POLICY_PATH, load_policy
from adr.record.store import RecordStore

OLD = "Run a test that reproduces the original failure, confirm it fails without"
NEW = OLD.replace("failure,", "failure with any test runner,")


def _setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """(current policy file, candidate, learn dir): a candidate as `propose` saves it."""
    target = tmp_path / "policy.yaml"
    shutil.copy(DEFAULT_POLICY_PATH, target)
    learn = tmp_path / "learn"
    text = (
        DEFAULT_POLICY_PATH.read_text()
        .replace(OLD, NEW)
        .replace('version: "11"', 'version: "11-ctest"')
    )
    candidate = learn / "proposals" / "abc.yaml"
    candidate.parent.mkdir(parents=True)
    candidate.write_text(text)
    meta = {"pattern": {"kind": "false_intervention", "key": "bugfix/outcome/x"}, "rationale": "r"}
    candidate.with_suffix(".json").write_text(json.dumps(meta))
    return target, candidate, learn


def _report(
    learn: Path, candidate: Path, target: Path, decision: str = "adopt", **kw: object
) -> None:
    c, p = load_policy(candidate), load_policy(target)
    report = {
        "candidate": f"{c.policy.version}@{c.hash[:12]}",
        "parent": f"{p.policy.version}@{p.hash[:12]}",
        "decision": decision,
        "reasons": [] if decision == "adopt" else ["no improvement on tuning"],
        "validation": {"delta": 0.1, "run_ids": [["c1", "p1"]]},
        **kw,
    }
    path = learn / "trials" / c.hash[:16] / "report.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(report))


def test_keep_needs_an_adopting_trial_against_the_current_policy(tmp_path: Path) -> None:
    target, candidate, learn = _setup(tmp_path)
    store = RecordStore(tmp_path / "record.sqlite")
    with pytest.raises(keep.KeepError, match="no trial report"):
        keep.keep(candidate, target, learn, store)
    _report(learn, candidate, target, decision="reject")
    with pytest.raises(keep.KeepError, match="its trial rejected it: no improvement"):
        keep.keep(candidate, target, learn, store)
    shutil.rmtree(learn / "trials")
    _report(learn, candidate, target, parent="6@000000000000")
    with pytest.raises(keep.KeepError, match="tried against 6@000000000000"):
        keep.keep(candidate, target, learn, store)
    assert target.read_text() == DEFAULT_POLICY_PATH.read_text()  # untouched
    store.close()


def test_keep_adopts_with_its_evidence(tmp_path: Path) -> None:
    target, candidate, learn = _setup(tmp_path)
    _report(learn, candidate, target)
    parent_hash = load_policy(target).hash
    store = RecordStore(tmp_path / "record.sqlite")
    label = keep.keep(candidate, target, learn, store)

    assert target.read_text() == candidate.read_text() and label.startswith("11-ctest@")
    [row] = store.policy_versions()
    assert (row["hash"], row["version"], row["parent_hash"]) == (
        load_policy(candidate).hash,
        "11-ctest",
        parent_hash,
    )
    added = [line for line in row["diff"].splitlines() if line.startswith("+")]
    assert any("original failure with any test runner" in line for line in added)
    found = json.loads(row["adoption_evidence_json"])
    assert found["proposal"]["pattern"]["kind"] == "false_intervention"
    assert found["trial"]["validation"]["run_ids"] == [["c1", "p1"]] and found["forced"] is False
    with pytest.raises(keep.KeepError, match="already the current policy"):
        keep.keep(candidate, target, learn, store)
    store.close()
    [entry] = keep.decisions(learn)
    assert entry["action"] == "keep" and entry["candidate"] == label


def test_a_forced_keep_is_logged_as_forced(tmp_path: Path) -> None:
    target, candidate, learn = _setup(tmp_path)
    store = RecordStore(tmp_path / "record.sqlite")
    keep.keep(candidate, target, learn, store, force=True)
    assert json.loads(store.policy_versions()[0]["adoption_evidence_json"])["forced"] is True
    assert keep.decisions(learn)[0]["forced"] is True
    store.close()


def test_reject_is_final_and_status_shows_it(tmp_path: Path) -> None:
    target, candidate, learn = _setup(tmp_path)
    assert "| abc | 11-ctest | false_intervention `bugfix/outcome/x` | untried | pending |" in (
        keep.status(learn, target)
    )
    keep.reject(candidate, learn, "too broad")
    fp = propose.fingerprint(load_policy(candidate).policy)
    assert propose.rejected(learn) == {fp}
    assert keep.decisions(learn)[0]["reason"] == "too broad"
    assert "| untried | reject |" in keep.status(learn, target)
    _report(learn, candidate, target)
    store = RecordStore(tmp_path / "record.sqlite")
    with pytest.raises(keep.KeepError, match="rejected before"):
        keep.keep(candidate, target, learn, store, force=True)
    store.close()


def test_adr_learn_keep_reject_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target, candidate, learn = _setup(tmp_path)
    common = ["--into", str(learn), "--to", str(target), "--project", str(tmp_path)]
    assert main(["learn", "status", *common]) == 0
    assert "Current policy: 11@" in capsys.readouterr().out
    assert main(["learn", "keep", str(candidate), *common]) == 1  # no trial yet
    assert "no trial report" in capsys.readouterr().err
    assert main(["learn", "keep", *common]) == 2  # no candidate given
    _report(learn, candidate, target)
    assert main(["learn", "keep", str(candidate), *common]) == 0
    assert "kept 11-ctest@" in capsys.readouterr().out
    assert len(RecordStore(tmp_path / ".adr" / "record.sqlite").policy_versions()) == 1
    assert main(["learn", "mine"]) == 2  # still needs its results
