"""R5: model tiers enabled by the run outcomes of the decisions they drive."""

from __future__ import annotations

from pathlib import Path

import pytest

from adr.core.claims import Claim
from adr.core.session import RunState
from adr.record.store import RecordStore
from adr.verify.calibration import Calibration
from adr.verify.labelling import calibrate_on_outcomes

THRESHOLDS = {"state": (0.95, 0.80), "outcome": (0.95, 0.80)}
MODEL, VERSION = "openai_decisions:gpt-6-luna", "t2-fallback-1"


def _run(db: Path, run_id: str, score: float | None, other: str = "supported") -> tuple[Path, str]:
    """One run: a template outcome claim settled by rules (status ``other``) and a
    request claim only T2 checked, at ``score`` (no verdict when None)."""
    store = RecordStore(db)
    try:
        store.ensure_run(
            RunState(run_id=run_id, harness="claude_code", adapter_version="t", capability="gate")
        )
        for cid, kind, source, status in (
            ("t", "outcome", "policy", other),
            ("d", "state", "request", "uncertain"),
        ):
            store.record_claim(
                Claim(
                    id=f"{run_id}/{cid}",
                    run_id=run_id,
                    text=cid,
                    kind=kind,  # type: ignore[arg-type]
                    source=source,  # type: ignore[arg-type]
                    required=True,
                    risk="high",
                    status=status,  # type: ignore[arg-type]
                    template_key=f"bugfix/{kind}/{cid}",
                )
            )
        if score is not None:
            store.record_check(
                run_id=run_id,
                claim_id=f"{run_id}/d",
                tier="T2",
                method="decision_model",
                model=MODEL,
                model_version=VERSION,
                result="x",
                score=score,
                evidence_hash=f"h-{run_id}",
            )
    finally:
        store.close()
    return db, run_id


def test_enough_right_done_decisions_enable_supported(tmp_path: Path) -> None:
    db = tmp_path / "r.sqlite"
    runs = [(*_run(db, f"r{i}", 0.97), True) for i in range(80)]
    calibration = calibrate_on_outcomes(runs, THRESHOLDS)
    entry = calibration.entries[f"{MODEL}|{VERSION}|state"]
    assert (entry.method, entry.supported_n, entry.precision) == ("outcome", 80, 1.0)
    assert entry.precision_low is not None and entry.precision_low >= 0.95 and entry.enabled
    assert not entry.refuted_enabled and entry.refuted_n == 0
    # The router gets the raw score back, allowed to settle supported only.
    assert calibration.calibrate(MODEL, VERSION, "state", 0.97) == (0.97, True, False)
    assert calibration.calibrate(MODEL, VERSION, "outcome", 0.97) is None  # never checked one


def test_wrong_done_decisions_keep_it_advisory(tmp_path: Path) -> None:
    db = tmp_path / "r.sqlite"
    runs = [(*_run(db, f"r{i}", 0.97), i % 10 != 0) for i in range(80)]  # 1 in 10 failed
    entry = calibrate_on_outcomes(runs, THRESHOLDS).entries[f"{MODEL}|{VERSION}|state"]
    assert entry.precision == pytest.approx(0.9) and not entry.enabled


def test_what_counts_as_done(tmp_path: Path) -> None:
    db = tmp_path / "r.sqlite"
    runs = [
        (*_run(db, "low", 0.90), False),  # below the threshold: not "done" by T2
        (*_run(db, "gap", 0.97, other="open"), False),  # another required claim open
        (*_run(db, "none", None), False),  # T2 never checked this run
        (*_run(db, "ok", 0.97), True),
    ]
    entry = calibrate_on_outcomes(runs, THRESHOLDS).entries[f"{MODEL}|{VERSION}|state"]
    assert (entry.supported_n, entry.precision) == (1, 1.0)
    assert entry.n == 1  # only the counted decision


def test_refutations_are_judged_by_failed_runs(tmp_path: Path) -> None:
    db = tmp_path / "r.sqlite"
    wrong = (*_run(db, "fixed-anyway", 0.05), True)  # refuted, yet the tests passed
    runs = [(*_run(db, f"r{i}", 0.05), False) for i in range(80)] + [wrong]
    entry = calibrate_on_outcomes(runs, THRESHOLDS).entries[f"{MODEL}|{VERSION}|state"]
    assert (entry.refuted_n, entry.supported_n) == (81, 0)
    # One wrong refutation in 81 keeps the lower bound under 0.95: still advisory.
    assert entry.refuted_precision == pytest.approx(80 / 81) and not entry.refuted_enabled
    runs += [(*_run(db, f"s{i}", 0.05), False) for i in range(60)]
    calibration = calibrate_on_outcomes(runs, THRESHOLDS)
    assert calibration.entries[f"{MODEL}|{VERSION}|state"].refuted_enabled  # 140 of 141
    assert calibration.calibrate(MODEL, VERSION, "state", 0.05) == (0.05, False, True)


def test_outcome_entries_override_the_base_and_survive_a_save(tmp_path: Path) -> None:
    db = tmp_path / "r.sqlite"
    runs = [(*_run(db, f"r{i}", 0.97), True) for i in range(80)]
    calibration = calibrate_on_outcomes(runs, THRESHOLDS, Calibration())
    calibration.save(tmp_path / "cal")
    loaded = Calibration.load(tmp_path / "cal")
    assert loaded is not None and loaded.calibrate(MODEL, VERSION, "state", 0.97) == (
        0.97,
        True,
        False,
    )
    assert (
        calibrate_on_outcomes([(tmp_path / "missing.sqlite", "x", True)], THRESHOLDS).entries == {}
    )


def test_adr_calibrate_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from adr.cli import main
    from adr.eval.runner import RunResult

    lines = []
    for i in range(3):
        run_dir = tmp_path / f"run{i}"
        _run(run_dir / ".adr" / "record.sqlite", f"r{i}", 0.97)
        lines.append(
            RunResult(
                task="t",
                arm="gate+d+t2",
                seed=1,
                run_id=f"r{i}",
                started_at="x",
                oracle_passed=True,
                run_dir=str(run_dir),
            ).model_dump_json()
        )
    results = tmp_path / "results.jsonl"
    results.write_text("\n".join(lines) + "\n")
    project = tmp_path / "project"
    project.mkdir()
    assert main(["calibrate", "--project", str(project), "--runs", str(results)]) == 0
    out = capsys.readouterr().out
    assert f"| {MODEL} | {VERSION} | state | outcome | 3 | - | 1.000 (n=3) |" in out
    assert "| no |" in out  # 3 runs can't clear a 0.95 lower bound
    assert Calibration.load(project / ".adr" / "calibration") is not None
    assert main(["calibrate", "--project", str(project), "--runs", str(tmp_path / "x")]) == 2
