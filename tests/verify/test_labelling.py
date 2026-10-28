from __future__ import annotations

import json
from pathlib import Path

import pytest

from adr.core.claims import Claim
from adr.record.store import RecordStore
from adr.verify.gateway import FakeModel
from adr.verify.judge import Judge
from adr.verify.labelling import (
    arb_questions,
    calibrate_judge_on_arb,
    calibrate_record,
    cohen_kappa,
    final_label,
    kappa_by_kind,
    label_outcomes_from_oracle,
)


def _row(label: str, source: str = "human", labeller: str = "a") -> dict[str, str]:
    return {"label": label, "source": source, "labeller": labeller}


def test_final_label() -> None:
    assert final_label([_row("supported", "oracle", "oracle"), _row("refuted")]) == 1
    assert final_label([_row("supported", labeller="a")]) is None  # one human isn't enough
    assert final_label([_row("supported", labeller="a"), _row("supported", labeller="b")]) == 1
    two_one = [_row("refuted", labeller=n) for n in "ab"] + [_row("supported", labeller="c")]
    assert final_label(two_one) == 0
    assert final_label([_row("supported", labeller="a"), _row("refuted", labeller="b")]) is None


def test_cohen_kappa() -> None:
    assert cohen_kappa([("supported", "supported"), ("refuted", "refuted")]) == 1.0
    assert cohen_kappa([("supported", "refuted"), ("refuted", "supported")]) == pytest.approx(-1.0)
    assert cohen_kappa([]) is None


def _store_with_verdicts(tmp_path: Path, n: int) -> RecordStore:
    store = RecordStore(tmp_path / "r.sqlite")
    for i in range(n):
        claim = Claim(
            id=f"run{i}/c",
            run_id=f"run{i}",
            text="t",
            kind="evidence_validity",
            source="policy",
            required=False,
            risk="high",
            template_key="k",
        )
        store.record_claim(claim)
        store.record_check(
            run_id=f"run{i}",
            claim_id=claim.id,
            tier="T3",
            method="judge",
            model="judge:m",
            model_version="judge-1",
            result="x",
            score=0.98 if i % 2 == 0 else 0.03,
            evidence_hash="h",
        )
        truth = "supported" if i % 2 == 0 else "refuted"
        store.add_label(claim.id, f"run{i}", truth, "human", "alice")
        store.add_label(claim.id, f"run{i}", truth, "human", "bob")
    return store


def test_calibrate_record_and_kappa(tmp_path: Path) -> None:
    store = _store_with_verdicts(tmp_path, 600)
    cal = calibrate_record(store, {"evidence_validity": (0.95, 0.8)})
    entry = cal.entries["judge:m|judge-1|evidence_validity"]
    assert entry.enabled and entry.method == "isotonic"
    result = cal.calibrate("judge:m", "judge-1", "evidence_validity", 0.98)
    assert result is not None and result[0] == pytest.approx(1.0) and result[1]
    assert kappa_by_kind(store) == {"evidence_validity": (1.0, 600)}


def test_oracle_labels_outcome_claims(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    for kind in ("outcome", "preserved_behavior"):
        store.record_claim(
            Claim(
                id=f"r/{kind}",
                run_id="r",
                text="t",
                kind=kind,  # type: ignore[arg-type]
                source="policy",
                required=True,
                risk="high",
                template_key="k",
            )
        )
    assert label_outcomes_from_oracle(store, "r", passed=False) == 1
    [label] = store.labels()
    assert (label["claim_id"], label["label"], label["source"]) == (
        "r/outcome",
        "refuted",
        "oracle",
    )


def _arb(root: Path) -> None:
    (root / "data").mkdir(parents=True)
    (root / "data" / "annotations.csv").write_text(
        "annotator_name,benchmark,task_id,model_name,exp_name,trajectory_success\n"
        "A,webarena,webarena.1,Agent-x,Agent-x_on_webarena,Successful\n"
        "B,webarena,webarena.1,Agent-x,Agent-x_on_webarena,Successful\n"
        "A,webarena,webarena.2,Agent-x,Agent-x_on_webarena,Unsuccessful\n"
        "A,webarena,webarena.3,Agent-x,Agent-x_on_webarena,Successful\n"
        "B,webarena,webarena.3,Agent-x,Agent-x_on_webarena,Unsuccessful\n"
    )
    folder = root / "cleaned" / "webarena" / "Agent-x" / "Agent-x_on_webarena"
    folder.mkdir(parents=True)
    for task in ("webarena.1", "webarena.2", "webarena.3"):
        (folder / f"{task}.json").write_text(
            json.dumps(
                {
                    "goal": f"goal of {task}",
                    "steps": [{"num": 0, "reasoning": "go", "action": "click('1')", "url": "u"}],
                }
            )
        )


def test_arb_questions(tmp_path: Path) -> None:
    _arb(tmp_path)
    got = list(arb_questions(tmp_path))
    assert sorted((i, label) for i, _, label in got) == [
        ("arb:Agent-x_on_webarena:webarena.1", 1),
        ("arb:Agent-x_on_webarena:webarena.2", 0),
    ]  # webarena.3: the experts split
    packet = next(p for i, p, _ in got if i.endswith("webarena.1"))
    assert packet.claim_kind == "outcome" and "click('1')" in packet.items[1].text


def test_calibrate_judge_on_arb(tmp_path: Path) -> None:
    _arb(tmp_path)

    def answer(system: str, prompt: str, schema: dict) -> dict:
        packet = json.loads(prompt.split("Evidence packet (JSON):\n", 1)[1])
        cited = [i["hash"] for i in packet["items"]]
        holds = "webarena.1" in prompt
        return {
            "choice": "supported" if holds else "refuted",
            "probability": 0.9 if holds else 0.1,
            "reason": "r",
            "evidence_hashes": cited,
        }

    entry, failed = calibrate_judge_on_arb(Judge(FakeModel(answer, answer)), tmp_path, "judge-1")
    assert failed == 0 and entry.kind == "outcome" and entry.model.startswith("judge:")


def test_repeat_verdicts_count_once_and_stale_labels_are_dropped(tmp_path: Path) -> None:
    """Three stops re-ask the same claim: one sample, its last. A label on an
    earlier packet doesn't carry over to the final one."""
    store = RecordStore(tmp_path / "r.sqlite")
    claim = Claim(
        id="r/c",
        run_id="r",
        text="t",
        kind="evidence_validity",
        source="policy",
        required=False,
        risk="high",
        template_key="k",
    )
    store.record_claim(claim)
    for i, (score, packet) in enumerate([(0.2, "p1"), (0.9, "p2"), (0.9, "p2")]):
        store.record_check(
            run_id="r",
            claim_id=claim.id,
            tier="T3",
            method="judge",
            model="judge:m",
            model_version="judge-1",
            result=str(i),
            score=score,
            evidence_hash=packet,
        )
    store.add_label(claim.id, "r", "refuted", "human", "alice", "p1")  # stale: the old packet
    store.add_label(claim.id, "r", "refuted", "human", "bob", "p1")
    [last] = __import__("adr.verify.labelling", fromlist=["x"]).last_verdicts(store)
    assert last["evidence_hash"] == "p2" and last["score"] == 0.9
    assert calibrate_record(store, {}).entries == {}  # the only labels are stale
    store.add_label(claim.id, "r", "supported", "human", "alice", "p2")
    store.add_label(claim.id, "r", "supported", "human", "bob", "p2")
    entry = calibrate_record(store, {}).entries["judge:m|judge-1|evidence_validity"]
    assert entry.n + 0 <= 1  # one claim, one sample, wherever split puts it


def test_a_failed_oracle_refutes_evidence_validity(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    for kind, source in (
        ("outcome", "policy"),
        ("evidence_validity", "policy"),
        ("outcome", "request"),
    ):
        store.record_claim(
            Claim(
                id=f"r/{kind}-{source}",
                run_id="r",
                text="t",
                kind=kind,  # type: ignore[arg-type]
                source=source,
                required=True,
                risk="high",
                template_key="k",  # type: ignore[arg-type]
            )
        )
    assert label_outcomes_from_oracle(store, "r", passed=True) == 1  # outcome only
    assert label_outcomes_from_oracle(store, "r", passed=False) == 2
    labelled = {(r["claim_id"], r["label"]) for r in store.labels()}
    assert ("r/evidence_validity-policy", "refuted") in labelled
    assert not any(c == "r/outcome-request" for c, _ in labelled)  # decomposer claims: no


def test_a_limited_arb_sample_mixes_benchmarks(tmp_path: Path) -> None:
    """With --limit, sorted order took only the alphabetically first benchmarks."""
    rows = ["annotator_name,benchmark,task_id,model_name,exp_name,trajectory_success"]
    for bench in ("assistantbench", "visualwebarena", "webarena", "workarena"):
        folder = tmp_path / "cleaned" / bench / "A" / f"A_on_{bench}"
        folder.mkdir(parents=True)
        for n in range(30):
            task = f"{bench}.{n}"
            rows.append(f"x,{bench},{task},A,A_on_{bench},Successful")
            (folder / f"{task}.json").write_text(json.dumps({"goal": "g", "steps": []}))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "annotations.csv").write_text("\n".join(rows) + "\n")
    picked = [i.split(":")[1] for i, _, _ in arb_questions(tmp_path, limit=20)]
    assert len({p.split("_on_")[1] for p in picked}) == 4
    assert picked == [i.split(":")[1] for i, _, _ in arb_questions(tmp_path, limit=20)]
