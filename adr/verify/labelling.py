"""Labels: the ground truth the model tiers are calibrated against.

Outcome claims are labelled by the benchmark's hidden tests (source "oracle").
Evidence-validity and assumption claims are labelled blind by two people, with a
third settling disagreements (source "human"); Cohen's kappa per claim kind says
how far the two agree. AgentRewardBench's expert-annotated web trajectories give
the judge labelled questions before our own labels exist.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from adr.record.store import RecordStore
from adr.verify.calibration import Calibration, Entry, fit, split
from adr.verify.evidence import EvidenceItem, Packet, evidence_item
from adr.verify.gateway import ModelError
from adr.verify.judge import Judge

LABELS = ("supported", "refuted", "uncertain")


def final_label(rows: list[dict[str, Any]]) -> int | None:
    """1 (holds), 0 (doesn't) or None for one claim's labels. The oracle wins;
    otherwise the human majority, once at least two agree. "uncertain" never
    counts towards a majority."""
    oracle = [r["label"] for r in rows if r["source"] == "oracle"]
    if oracle:
        return 1 if oracle[-1] == "supported" else 0
    latest: dict[str, str] = {}
    for r in rows:
        if r["source"] == "human":
            latest[r["labeller"]] = r["label"]
    votes = Counter(v for v in latest.values() if v != "uncertain")
    if not votes:
        return None
    (label, count), *rest = votes.most_common()
    if count < 2 or (rest and rest[0][1] == count):
        return None
    return 1 if label == "supported" else 0


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Agreement between two labellers beyond chance."""
    if not pairs:
        return None
    observed = sum(a == b for a, b in pairs) / len(pairs)
    first = Counter(a for a, _ in pairs)
    second = Counter(b for _, b in pairs)
    expected = sum(first[k] * second[k] for k in LABELS) / len(pairs) ** 2
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def kappa_by_kind(store: RecordStore) -> dict[str, tuple[float | None, int]]:
    """Kappa per claim kind between the first two human labellers of each claim."""
    kinds = {v["claim_id"]: json.loads(v["claim_json"])["kind"] for v in store.model_verdicts()}
    by_claim: dict[str, dict[str, str]] = defaultdict(dict)
    for r in store.labels():
        if r["source"] == "human":
            by_claim[r["claim_id"]].setdefault(r["labeller"], r["label"])
    pairs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for claim_id, answers in by_claim.items():
        if len(answers) >= 2 and claim_id in kinds:
            a, b = list(answers.values())[:2]
            pairs[kinds[claim_id]].append((a, b))
    return {kind: (cohen_kappa(p), len(p)) for kind, p in pairs.items()}


def label_outcomes_from_oracle(store: RecordStore, run_id: str, passed: bool) -> int:
    """Label the run's policy claims from the hidden tests. Returns how many.

    Outcome claims get the oracle's result. A failed oracle also refutes the
    evidence-validity claims: a proof test that passed while the hidden tests
    still fail did not exercise the reported failure. A pass says nothing about
    them, so they get no label then."""
    count = 0
    for row in store.latest_claims(run_id):
        claim = json.loads(row["claim_json"])
        if claim["source"] != "policy":
            continue  # decomposer and agent claims are about more than the outcome
        if claim["kind"] == "outcome":
            label = "supported" if passed else "refuted"
        elif claim["kind"] == "evidence_validity" and not passed:
            label = "refuted"
        else:
            continue
        store.add_label(row["claim_id"], run_id, label, "oracle", "oracle")
        count += 1
    return count


def last_verdicts(store: RecordStore) -> list[dict[str, Any]]:
    """Each claim's last verdict per model and prompt version: the run's final
    state. Earlier stops' verdicts are on evidence the run moved past."""
    last: dict[tuple[str, str, str], dict[str, Any]] = {}
    for v in store.model_verdicts():
        last[(v["claim_id"], v["model"], v["model_version"])] = v
    return list(last.values())


def calibrate_record(
    store: RecordStore,
    thresholds: dict[str, tuple[float, float]],
    base: Calibration | None = None,
) -> Calibration:
    """Fit an entry per (model, prompt version, claim kind) from each claim's last
    verdict and its final label, on top of ``base`` (e.g. AgentRewardBench).
    ``thresholds`` maps a claim kind to its (supported, refuted) thresholds.

    A person's label counts only for the evidence they saw: a label on a packet
    that is no longer a claim's last is stale and left out."""
    verdicts = last_verdicts(store)
    current: dict[str, set[str]] = defaultdict(set)
    for v in verdicts:
        current[v["claim_id"]].add(v["evidence_hash"])
    labels: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in store.labels():
        if r["evidence_hash"] is None or r["evidence_hash"] in current[r["claim_id"]]:
            labels[r["claim_id"]].append(r)
    groups: dict[tuple[str, str, str], list[tuple[str, float, int]]] = defaultdict(list)
    for v in verdicts:
        label = final_label(labels.get(v["claim_id"], []))
        if label is not None:
            kind = json.loads(v["claim_json"])["kind"]
            groups[(v["model"], v["model_version"], kind)].append(
                (v["claim_id"], float(v["score"]), label)
            )
    entries = dict(base.entries) if base else {}
    for (model, version, kind), items in groups.items():
        supported, refuted = thresholds.get(kind, (0.95, 0.8))
        entry = fit(
            model, version, kind, *split(items), threshold=supported, refuted_threshold=refuted
        )
        entries[f"{model}|{version}|{kind}"] = entry
    return Calibration(entries)


# --- AgentRewardBench ------------------------------------------------------

STEP_CAP = 400  # characters of reasoning per step


def arb_questions(root: Path, limit: int | None = None) -> Iterator[tuple[str, Packet, int]]:
    """Judge questions from a local AgentRewardBench download (huggingface
    McGill-NLP/agent-reward-bench): for each annotated trajectory, the goal and
    the agent's steps, labelled 1 when the expert majority said it succeeded.

    Reads ``data/annotations.csv`` and
    ``cleaned/<benchmark>/<agent>/<experiment>/<task_id>.json``; trajectories
    missing from the download are skipped."""
    votes: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    with (root / "data" / "annotations.csv").open(newline="") as f:
        for row in csv.DictReader(f):
            key = (row["benchmark"], row["model_name"], row["exp_name"], row["task_id"])
            votes[key].append(row["trajectory_success"])
    yielded = 0
    # A fixed order hashed from each trajectory's id: a --limit sample then mixes
    # all four benchmarks (sorted order took only the first two), and the same
    # limit always picks the same questions.
    order = sorted(votes.items(), key=lambda kv: hashlib.sha256("|".join(kv[0]).encode()).digest())
    for (benchmark, agent, experiment, task_id), answers in order:
        counts = Counter(answers)
        if counts["Successful"] == counts["Unsuccessful"]:
            continue  # the experts split: no label
        path = root / "cleaned" / benchmark / agent / experiment / f"{task_id}.json"
        try:
            trajectory = json.loads(path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        steps = "\n".join(
            f"step {s.get('num')}: {str(s.get('reasoning') or '')[:STEP_CAP]}\n"
            f"  action: {s.get('action')}  url: {s.get('url')}"
            for s in trajectory.get("steps", [])
        )
        goal = str(trajectory.get("goal", ""))
        items: list[EvidenceItem] = [
            evidence_item("request", "the task goal", goal, 4000),
            evidence_item("trajectory", "the agent's steps", steps, 16000),
        ]
        packet = Packet(
            claim=f"The web agent completed the task: {goal}",
            claim_kind="outcome",
            question="Did the agent's actions complete the task as the goal states?",
            items=items,
        )
        yield (
            f"arb:{experiment}:{task_id}",
            packet,
            int(counts["Successful"] > counts["Unsuccessful"]),
        )
        yielded += 1
        if limit is not None and yielded >= limit:
            return


def calibrate_judge_on_arb(
    judge: Judge, root: Path, version: str, limit: int | None = None, timeout_s: float = 60.0
) -> tuple[Entry, int]:
    """Run the judge on AgentRewardBench questions and fit its outcome entry.
    Returns the entry and how many questions the judge failed on."""
    items: list[tuple[str, float, int]] = []
    failed = 0
    for item_id, packet, label in arb_questions(root, limit):
        try:
            items.append((item_id, judge.judge(packet, timeout_s).score, label))
        except ModelError:  # one bad answer does not stop calibration
            failed += 1
    return fit(judge.name, version, "outcome", *split(items), threshold=0.95), failed
