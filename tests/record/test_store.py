from __future__ import annotations

from pathlib import Path

from adr.core.claims import Claim
from adr.core.events import DecisionEvent
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.record.artifacts import ArtifactStore
from adr.record.store import MIGRATIONS, RecordStore

EXPECTED_TABLES = {
    "runs",
    "events",
    "unchecked",
    "claims",
    "claim_edges",
    "evidence",
    "checks",
    "objections",
    "verdicts",
    "policy_versions",
}


def _run() -> RunState:
    return RunState(run_id="r1", harness="claude_code", adapter_version="0", capability="advise")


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


def test_schema_and_migrations_are_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "r.sqlite"
    store = RecordStore(path)
    tables = {r["name"] for r in store._all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= EXPECTED_TABLES
    assert store.schema_version == len(MIGRATIONS)
    store.close()
    store = RecordStore(path)  # reopening must not re-run migrations
    assert store.schema_version == len(MIGRATIONS)
    store.close()


def test_event_and_verdict(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    store.ensure_run(_run())
    store.ensure_run(_run())  # idempotent
    ev = _event(agent_message="done")
    assert store.record_event(ev) is True
    assert store.record_event(ev) is False
    assert store.has_event(ev.event_id)
    store.record_verdict(ev, Verdict(decision="advise", feedback="fb", record_id="rec1"), ["cap"])
    assert len(store.list_runs()) == 1
    [row] = store.verdicts_for_run("r1")
    assert (row["decision"], row["event_id"], row["guardrail_hits_json"]) == (
        "advise",
        ev.event_id,
        '["cap"]',
    )


def test_redaction_before_write(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    secret = "sk-ant-api03-" + "z" * 40
    ev = _event(agent_message=f"used key {secret}")
    store.record_event(ev)
    store.record_verdict(ev, Verdict(decision="advise", feedback=secret, record_id="r"))
    dump = "\n".join(str(r) for r in store.events_for_run("r1") + store.verdicts_for_run("r1"))
    assert secret not in dump


def test_claim_history_is_append_only(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    claim = Claim(
        id="c2",
        run_id="r1",
        parents=["c1"],
        text="t",
        kind="outcome",
        source="request",
        required=True,
        risk="high",
        template_key="k",
    )
    store.record_claim(claim)
    store.record_claim(claim.model_copy(update={"status": "supported"}))
    history = store._all("SELECT seq, status FROM claims WHERE claim_id='c2' ORDER BY seq")
    assert [(h["seq"], h["status"]) for h in history] == [(0, "open"), (1, "supported")]
    [latest] = store.latest_claims("r1")
    assert latest["status"] == "supported"
    assert store._all("SELECT parent_id, child_id FROM claim_edges") == [
        {"parent_id": "c1", "child_id": "c2"}
    ]


def test_artifacts_are_content_addressed_and_redacted(tmp_path: Path) -> None:
    arts = ArtifactStore(tmp_path / "a")
    h1 = arts.put_text("1 passed")
    assert arts.put_text("1 passed") == h1
    assert arts.get_text(h1) == "1 passed"
    assert (tmp_path / "a" / h1[:2] / h1).exists()
    h2 = arts.put_text("token ghp_" + "x" * 36)
    assert "ghp_" not in arts.get_text(h2)


def test_record_check(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    check_id = store.record_check(
        run_id="r1",
        claim_id="*",
        tier="decompose",
        method="decomposer",
        model="claude-opus-5-5",
        model_version="p1",
        latency_ms=1200,
        cost_usd=0.01,
        result="fallback: key sk-ant-api03-" + "q" * 40,
    )
    [row] = store.checks_for_run("r1")
    assert row["check_id"] == check_id
    assert (row["tier"], row["model"], row["latency_ms"], row["cost_usd"]) == (
        "decompose",
        "claude-opus-5-5",
        1200,
        0.01,
    )
    assert "sk-ant" not in row["result"]  # redacted before write


def test_many_processes_opening_a_new_record_at_once(tmp_path: Path) -> None:
    """Every opener used to read the version outside a transaction, so two of them
    could both try to create the tables (audit finding 16)."""
    import subprocess
    import sys

    code = (
        "import sys, time\n"
        "from adr.record.store import RecordStore\n"
        "time.sleep(max(0, float(sys.argv[2]) - time.time()))\n"
        "RecordStore(sys.argv[1]).close()\n"
    )
    for attempt in range(3):
        db = tmp_path / f"r{attempt}.sqlite"
        start = f"{__import__('time').time() + 1.0}"
        procs = [
            subprocess.Popen([sys.executable, "-c", code, str(db), start], stderr=subprocess.PIPE)
            for _ in range(8)
        ]
        errors = [p.communicate()[1].decode() for p in procs if p.wait() != 0]
        assert errors == [], errors[0]
        store = RecordStore(db)
        assert store.schema_version == len(
            __import__("adr.record.store", fromlist=["x"]).MIGRATIONS
        )
        store.close()
