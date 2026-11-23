"""Coverage claims inside a run (docs/09): an uncovered request part becomes a coverage
claim that goes through the relevance check, advises until its decide check is
calibrated on coverage claims, then gates at the stop."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.runtime import Runtime
from adr.verify.decision_models.base import Decision
from adr.verify.evidence import Packet
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session, _claim

DECIDE = ("decide", {"question": "Are finished uploads marked completed?", "evidence": ["diff"]})
COVERAGE = "s/uncovered/s/d/part/p2"  # the part nothing covers
DECOMPOSITION = {
    "parts": [
        {"id": "p1", "text": "mark finished uploads completed"},
        {"id": "p2", "text": "log the failures"},
    ],
    "claims": [{**_claim("marks", [DECIDE]), "covers": ["p1"]}],
}


class T2:
    """Claim checks get ``p`` by claim kind; relevance questions get "yes", except for
    coverage claims when ``coverage_relevant`` is False."""

    name = "fake:t2"

    def __init__(self, p: dict[str, float], coverage_relevant: bool = True) -> None:
        self.p, self.coverage_relevant = p, coverage_relevant

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        if packet.claim_kind == "relevance":
            coverage = packet.claim.startswith("The request asks for")
            p = 0.05 if coverage and not self.coverage_relevant else 0.95
        else:
            p = self.p[packet.claim_kind]
        choice = "supported" if p >= 0.6 else "refuted" if p <= 0.4 else "uncertain"
        return Decision(choice, p, 5, 0.0001, "fake-t2")  # type: ignore[arg-type]


class CoverageSession(Session):
    def __init__(
        self,
        runtime: Runtime,
        tmp_path: Path,
        t2: T2 | None,
        calibrated: frozenset[str] = frozenset(),
    ) -> None:
        self.rt = Runtime(
            runtime.store,
            runtime.artifacts,
            {"claude_code": "gate"},
            decomposer_model=FakeModel(DECOMPOSITION),
            decision_model=t2,
            # A pass-through calibration, but only for the listed claim kinds.
            calibrate=lambda model, version, kind, p: (
                (p, True, True) if kind in calibrated else None
            ),
            claims_in_background=False,
        )
        self.workdir = tmp_path


def _row(s: Session, claim_id: str) -> dict[str, Any]:
    rows = {c["claim_id"]: json.loads(c["claim_json"]) for c in s.rt.store.latest_claims("s")}
    return rows[claim_id]  # type: ignore[no-any-return]


def test_an_uncovered_part_becomes_a_coverage_claim_that_advises(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = CoverageSession(runtime, tmp_path, T2({"state": 0.99, "coverage": 0.05}))
    s.start()
    s.prove_template_claims()
    row = _row(s, COVERAGE)
    assert row["kind"] == "coverage" and row["required"]
    assert row["template_key"].endswith("/coverage/uncovered")
    assert s.stop().decision == "advise"  # T2 said not done, but it isn't calibrated


def test_a_calibration_of_other_kinds_does_not_make_coverage_gate(
    runtime: Runtime, tmp_path: Path
) -> None:
    every_other = frozenset({"outcome", "preserved_behavior", "state", "scope"})
    s = CoverageSession(
        runtime, tmp_path, T2({"state": 0.99, "coverage": 0.05}), calibrated=every_other
    )
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "advise" and verdict.claim_ids == [COVERAGE]


def test_a_coverage_calibration_makes_it_gate(runtime: Runtime, tmp_path: Path) -> None:
    s = CoverageSession(
        runtime,
        tmp_path,
        T2({"state": 0.99, "coverage": 0.05}),
        calibrated=frozenset({"state", "coverage"}),
    )
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "block" and verdict.claim_ids == [COVERAGE]
    assert _row(s, COVERAGE)["status"] == "refuted"


def test_a_part_the_request_does_not_need_is_demoted(runtime: Runtime, tmp_path: Path) -> None:
    s = CoverageSession(
        runtime,
        tmp_path,
        T2({"state": 0.99, "coverage": 0.05}, coverage_relevant=False),
        calibrated=frozenset({"state", "coverage"}),
    )
    s.start()
    s.prove_template_claims()
    assert not _row(s, COVERAGE)["required"]
    assert s.stop().decision == "allow"  # the invented part can't block


def test_without_a_decision_model_coverage_only_advises(runtime: Runtime, tmp_path: Path) -> None:
    s = CoverageSession(runtime, tmp_path, None)
    s.start()
    assert not _row(s, COVERAGE)["required"]
