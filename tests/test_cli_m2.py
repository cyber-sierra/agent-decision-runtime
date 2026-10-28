"""`adr label`, `adr calibrate` and `adr models bench` on a prepared record."""

from __future__ import annotations

from pathlib import Path

import pytest

from adr.cli import main
from adr.core import paths
from adr.core.claims import Claim
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.verify.calibration import Calibration
from adr.verify.evidence import EvidenceItem, Packet


def _prepare(project: Path, n: int) -> None:
    store = RecordStore(paths.db_path(project))
    artifacts = ArtifactStore(paths.artifacts_dir(project))
    for i in range(n):
        claim = Claim(
            id=f"run{i}/c",
            run_id=f"run{i}",
            text="The test exercises completion",
            kind="evidence_validity",
            source="policy",
            required=False,
            risk="high",
            template_key="k",
        )
        store.record_claim(claim)
        packet = Packet(
            claim.text, claim.kind, "Does it?", [EvidenceItem("request", "req", f"task {i}", "h")]
        )
        store.record_check(
            run_id=claim.run_id,
            claim_id=claim.id,
            tier="T3",
            method="judge",
            model="judge:m",
            model_version="judge-1",
            result="x",
            score=0.99 if i % 2 == 0 else 0.02,
            evidence_hash=artifacts.put_text(packet.to_json()),
        )
    store.close()


def test_label_is_blind_and_records_per_labeller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare(tmp_path, 2)
    answers = iter(["s", "r"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(["label", "--labeller", "alice", "--project", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "task 0" in out and "0.99" not in out  # evidence shown, verdict hidden
    store = RecordStore(paths.db_path(tmp_path))
    assert [(r["labeller"], r["label"]) for r in store.labels()] == [
        ("alice", "supported"),
        ("alice", "refuted"),
    ]
    store.close()
    assert main(["label", "--labeller", "alice", "--project", str(tmp_path)]) == 0
    assert "Nothing left for alice" in capsys.readouterr().out


def test_calibrate_from_labels(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _prepare(tmp_path, 600)
    store = RecordStore(paths.db_path(tmp_path))
    for v in store.model_verdicts():
        truth = "supported" if v["score"] > 0.5 else "refuted"
        for who in ("alice", "bob"):
            store.add_label(v["claim_id"], v["run_id"], truth, "human", who)
    store.close()
    assert main(["calibrate", "--project", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "| judge:m | judge-1 | evidence_validity | isotonic |" in out and "| yes |" in out
    cal = Calibration.load(paths.adr_dir(tmp_path) / "calibration")
    assert cal is not None and cal.calibrate("judge:m", "judge-1", "evidence_validity", 0.99) == (
        1.0,
        True,
        True,
    )
    assert main(["label", "--kappa", "--project", str(tmp_path)]) == 0
    assert "evidence_validity: kappa 1.00 over 600 claims" in capsys.readouterr().out


def test_models_bench_needs_recorded_packets_and_a_tier(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["models", "bench", "--project", str(tmp_path)]) == 0
    assert "No recorded evidence packets" in capsys.readouterr().out
    _prepare(tmp_path, 1)
    assert main(["models", "bench", "--project", str(tmp_path)]) == 1
    assert "no model tier is configured" in capsys.readouterr().err


def test_setup_writes_every_role_and_warns_on_a_same_family_judge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from adr import config as cfg

    rc = main(
        [
            "setup",
            "--project",
            str(tmp_path),
            "--judge-model",
            "anthropic:claude-opus-5-5",
            "--decision-backend",
            "openai_decisions",
            "--decision-model",
            "gpt-6-luna",
            "--level",
            "gate",
        ]
    )
    assert rc == 0
    assert "same model family" in capsys.readouterr().err
    config = cfg.read_file(tmp_path)
    assert config.judge is not None and config.judge.model == "anthropic:claude-opus-5-5"
    assert config.decision is not None and config.decision.backend == "openai_decisions"

    assert (
        main(
            [
                "setup",
                "--project",
                str(tmp_path),
                "--decision-backend",
                "jev",
                "--decision-model",
                "jev",
            ]
        )
        == 1
    )
    assert "jev needs an endpoint" in capsys.readouterr().err


def test_setup_test_call_failing_saves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from adr import config as cfg

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rc = main(
        [
            "setup",
            "--project",
            str(tmp_path),
            "--test",
            "--decision-backend",
            "openai_decisions",
            "--decision-model",
            "gpt-6-luna",
        ]
    )
    out = capsys.readouterr()
    assert rc == 1 and "decision: FAILED: OPENAI_API_KEY is not set" in out.out
    assert "not saved" in out.err and cfg.read_file(tmp_path).decision is None


def test_setup_keeps_a_roles_other_settings(tmp_path: Path) -> None:
    from adr import config as cfg

    args = ["setup", "--project", str(tmp_path)]
    assert (
        main(
            [
                *args,
                "--judge-model",
                "openai:llama-3",
                "--judge-base-url",
                "https://gw.example/v1",
                "--judge-key-env",
                "GW_API_KEY",
            ]
        )
        == 0
    )
    assert main([*args, "--judge-model", "openai:llama-3.1"]) == 0
    judge = cfg.read_file(tmp_path).judge
    assert judge is not None and judge.model == "openai:llama-3.1"
    assert (judge.base_url, judge.api_key_env) == ("https://gw.example/v1", "GW_API_KEY")


def test_setup_test_calls_are_never_served_from_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from adr import config as cfg
    from adr.cli import _test_models

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = cfg.Config(judge=cfg.ModelRole(model="openai:gpt-6"))
    cache = paths.adr_dir(tmp_path) / "cache" / "models"
    cache.mkdir(parents=True)
    (cache / "anything.json").write_text("{}")
    assert _test_models(tmp_path, config) == 1  # no key: a real call, which fails
    assert "judge: FAILED: OPENAI_API_KEY is not set" in capsys.readouterr().out


def test_unknown_model_cost_is_unknown_in_the_eval(tmp_path: Path) -> None:
    from adr.eval.runner import record_metrics

    store = RecordStore(paths.db_path(tmp_path))
    store.record_check(
        run_id="r", claim_id="c", tier="T3", method="judge", result="x", cost_usd=None
    )
    store.close()
    metrics = record_metrics(paths.db_path(tmp_path), "r")
    assert metrics is not None and metrics.cost_usd is None and metrics.model_calls == 1


def test_prune_deletes_old_unlabelled_runs_and_their_artifacts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import sqlite3
    import time

    _prepare(tmp_path, 3)  # run0..run2, each with a stored evidence packet
    from adr.core.session import RunState

    store = RecordStore(paths.db_path(tmp_path))
    for i in range(3):
        store.ensure_run(
            RunState(
                run_id=f"run{i}", harness="claude_code", adapter_version="0", capability="gate"
            )
        )
    store.add_label("run1/c", "run1", "supported", "human", "alice", None)
    store.close()
    conn = sqlite3.connect(paths.db_path(tmp_path))
    conn.execute("UPDATE runs SET started_at = '2000-01-01T00:00:00+00:00'")
    conn.commit()
    conn.close()
    artifacts = paths.artifacts_dir(tmp_path)
    old = time.time() - 40 * 86400
    for f in artifacts.glob("??/*"):
        os.utime(f, (old, old))
    fresh = ArtifactStore(artifacts).put_text("written just now, not yet recorded")

    assert main(["prune", "--older-than", "30", "--project", str(tmp_path)]) == 0
    assert "Deleted 2 runs and 2 artifacts" in capsys.readouterr().out
    store = RecordStore(paths.db_path(tmp_path))
    assert [v["run_id"] for v in store.model_verdicts()] == ["run1"]  # labelled: kept
    store.close()
    assert ArtifactStore(artifacts).exists(fresh)  # too new to prune
