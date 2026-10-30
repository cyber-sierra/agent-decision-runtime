"""The regression suite (build plan 5.6): recorded decisions a policy must keep
getting right, replayed with no live agent.

A case is one eval run's events up to one verdict, as a replayable trajectory,
plus what ADR should have done at that last event:

- ``intervene``: ADR blocked or advised on a required claim that was refuted
  then, or on a run the hidden tests failed. A candidate that lets that stop
  through has lost a real catch. One per claim per run.
- ``allow``: the run's first intervention, on a run the hidden tests passed: a
  false intervention. Only the first, since everything after it was shaped by
  ADR's feedback.

Cases are content-addressed: the file name is the sha256 of the case, so the same
decision mined twice is one case. A policy is judged against its parent: it
regresses on a case the parent passes and it fails. Cases the parent fails
(false interventions not yet fixed) are what a candidate tries to fix.

Replay runs the deterministic tiers only, at observe level, with no workspace:
a check that reads the repository settles differently than it did live. Both
policies replay under the same conditions, so the comparison stays fair.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from adr.adapters.replay import ReplayAdapter
from adr.core import paths
from adr.core.verdict import Verdict
from adr.eval.runner import RunResult
from adr.policy.store import LoadedPolicy
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.runtime import Runtime

Expected = Literal["intervene", "allow"]
INTERVENTIONS = ("block", "ask_human", "advise")


def intervened(verdict: Verdict | dict[str, Any]) -> bool:
    """Whether ADR intervened, or would have at a higher level."""
    if isinstance(verdict, Verdict):
        decision, downgraded = verdict.decision, verdict.downgraded_from
    else:
        decision, downgraded = verdict["decision"], verdict["downgraded_from"]
    return decision in INTERVENTIONS or downgraded in INTERVENTIONS


@dataclass(frozen=True)
class Case:
    expected: Expected
    key: str  # the template key of the claim involved, or "<checkpoint>/risk_gate"
    source_run: str
    events: list[dict[str, Any]]  # recorded DecisionEvents, tool output inlined

    def to_json(self) -> str:
        return json.dumps(
            {
                "expected": self.expected,
                "key": self.key,
                "source_run": self.source_run,
                "events": self.events,
            },
            sort_keys=True,
        )

    @property
    def id(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()

    @classmethod
    def from_json(cls, text: str) -> Case:
        data = json.loads(text)
        return cls(data["expected"], data["key"], data["source_run"], data["events"])


def _events(store: RecordStore, artifacts: ArtifactStore, run_id: str) -> list[dict[str, Any]]:
    """The run's events as recorded, each tool output put back from the artifact
    store so the replay sees what the live run saw."""
    outputs = {
        e["source_event_id"]: e["artifact_hash"]
        for e in store.evidence_for_run(run_id)
        if e["kind"] == "command_output"
    }
    events = []
    for row in store.events_for_run(run_id):
        event = json.loads(row["payload_json"])
        digest = outputs.get(row["event_id"])
        result = event.get("result")
        if digest and result is not None and artifacts.exists(digest):
            result["output"] = artifacts.get_text(digest)
            result["output_refs"] = [r for r in result.get("output_refs", []) if r != digest]
        events.append(event)
    return events


@dataclass(frozen=True)
class Intervention:
    event_id: str
    # The cited claims' template keys; else "pre_action/risk_gate" or "<checkpoint>/uncited".
    keys: list[str]
    # A cited required claim was refuted at the time, or the hidden tests failed:
    # stopping the agent there was right, even on a run that went on to pass.
    justified: bool


def interventions(store: RecordStore, result: RunResult) -> list[Intervention]:
    """Every verdict in the run where ADR intervened (or would have), in order."""
    history = store.claim_history(result.run_id)
    checkpoints = {e["event_id"]: e["checkpoint"] for e in store.events_for_run(result.run_id)}
    claims = {h["claim_id"]: json.loads(h["claim_json"]) for h in history}

    def refuted_at(claim_id: str, when: str) -> bool:
        rows = [
            h["status"] for h in history if h["claim_id"] == claim_id and h["recorded_at"] <= when
        ]
        return bool(rows) and rows[-1] == "refuted"

    found = []
    for v in store.verdicts_for_run(result.run_id):
        if not intervened(v):
            continue
        cited = [c for c in json.loads(v["verdict_json"]).get("claim_ids") or [] if c in claims]
        checkpoint = checkpoints.get(v["event_id"], "?")
        fallback = "pre_action/risk_gate" if checkpoint == "pre_action" else f"{checkpoint}/uncited"
        found.append(
            Intervention(
                v["event_id"],
                list(dict.fromkeys(claims[c]["template_key"] for c in cited)) or [fallback],
                not result.oracle_passed
                or any(claims[c]["required"] and refuted_at(c, v["recorded_at"]) for c in cited),
            )
        )
    return found


def extract(result: RunResult) -> list[Case]:
    """The cases one eval run gives. None for an unscored run or one without ADR."""
    run_dir = Path(result.run_dir)
    db = paths.db_path(run_dir)
    if result.error is not None or not db.exists():
        return []
    store = RecordStore(db)
    try:
        events = _events(store, ArtifactStore(paths.artifacts_dir(run_dir)), result.run_id)
        found = interventions(store, result)
    finally:
        store.close()
    position = {e["event_id"]: i for i, e in enumerate(events)}
    cases: list[Case] = []
    caught: set[str] = set()
    for i, hit in enumerate(found):
        if hit.event_id not in position:
            continue
        upto = events[: position[hit.event_id] + 1]
        if hit.justified:
            for key in hit.keys:
                if key not in caught:
                    caught.add(key)
                    cases.append(Case("intervene", key, result.run_id, upto))
        elif i == 0:
            cases.append(Case("allow", hit.keys[0], result.run_id, upto))
    return cases


def save(cases: list[Case], directory: Path) -> list[Path]:
    """Write each case as <sha256>.json; an existing case is left as it is."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for case in cases:
        path = directory / f"{case.id}.json"
        if not path.exists():
            path.write_text(case.to_json())
            written.append(path)
    return written


def load(directory: Path) -> list[Case]:
    return [Case.from_json(p.read_text()) for p in sorted(directory.glob("*.json"))]


def run_case(
    case: Case, policy: LoadedPolicy, store: RecordStore, artifacts: ArtifactStore
) -> bool:
    """Whether ``policy`` makes the expected decision at the case's last event."""
    runtime = Runtime(store, artifacts, policy=policy)
    adapter = ReplayAdapter()
    run_id = f"regress-{case.id[:12]}-{policy.hash[:12]}"
    verdict: Verdict | None = None
    for recorded in case.events:
        verdict = runtime.handle(
            adapter.translate({**recorded, "run_id": run_id}, recorded["checkpoint"])
        )
    assert verdict is not None, "a case has at least one event"
    return intervened(verdict) == (case.expected == "intervene")


@dataclass(frozen=True)
class SuiteResult:
    passed: dict[str, bool]  # by case id

    @property
    def failed(self) -> list[str]:
        return [cid for cid, ok in self.passed.items() if not ok]


def run_suite(cases: list[Case], policy: LoadedPolicy) -> SuiteResult:
    with tempfile.TemporaryDirectory(prefix="adr-regress-") as tmp:
        store = RecordStore(Path(tmp) / "record.sqlite")
        try:
            artifacts = ArtifactStore(Path(tmp) / "artifacts")
            return SuiteResult({c.id: run_case(c, policy, store, artifacts) for c in cases})
        finally:
            store.close()


def regressions(candidate: SuiteResult, parent: SuiteResult) -> list[str]:
    """Cases the parent passes and the candidate fails."""
    return [cid for cid, ok in parent.passed.items() if ok and not candidate.passed.get(cid, False)]
