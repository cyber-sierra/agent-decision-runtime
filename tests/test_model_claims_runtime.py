"""R4 inside a run: request claims checked by the model tiers advise until the model
is calibrated, then settle like any other claim."""

from __future__ import annotations

import json
from pathlib import Path

from adr.record.report import render_summary
from adr.runtime import Runtime
from adr.verify.decision_models.base import Decision
from adr.verify.evidence import Packet
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session, _claim

DECIDE = (
    "decide",
    {"question": "Does the change mark finished uploads completed?", "evidence": ["diff"]},
)
MISSING = ("file_exists", {"path": "app/never.py"})


class FakeT2:
    """Relevance questions get "yes"; claim questions get ``p``."""

    name = "fake:t2"

    def __init__(self, p: float) -> None:
        self.p = p

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        p = 0.95 if packet.claim_kind == "relevance" else self.p
        choice = "supported" if p >= 0.6 else "refuted" if p <= 0.4 else "uncertain"
        return Decision(choice, p, 5, 0.0001, "fake-t2")  # type: ignore[arg-type]


class ModelSession(Session):
    def __init__(
        self,
        runtime: Runtime,
        tmp_path: Path,
        checks: list[tuple[str, dict[str, object]]],
        t2: FakeT2 | None = None,
        calibrated: bool = False,
    ) -> None:
        self.rt = Runtime(
            runtime.store,
            runtime.artifacts,
            {"claude_code": "gate"},
            decomposer_model=FakeModel({"claims": [_claim("marks", checks)]}),
            decision_model=t2,
            # A calibration that passes the model's score through, allowed both ways.
            calibrate=(lambda model, version, kind, p: (p, True, True)) if calibrated else None,
            claims_in_background=False,
        )
        self.workdir = tmp_path


def _status(s: Session, claim_id: str) -> str:
    rows = {c["claim_id"]: json.loads(c["claim_json"]) for c in s.rt.store.latest_claims("s")}
    return str(rows[claim_id]["status"])


def test_an_uncalibrated_model_check_advises_and_never_blocks(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = ModelSession(runtime, tmp_path, [DECIDE], FakeT2(0.1))
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "advise" and verdict.claim_ids == ["s/d/marks"]
    assert verdict.feedback == "ADR: 2 of 3 required claims supported. Details: .adr/reports/s.md"
    # The report says why this claim only advises.
    assert "Only an uncalibrated model check can settle it" in render_summary(runtime.store, "s")
    assert _status(s, "s/d/marks") == "uncertain"  # T2 said refuted, but only as advice


def test_without_any_model_the_claim_advises_too(runtime: Runtime, tmp_path: Path) -> None:
    s = ModelSession(runtime, tmp_path, [DECIDE])
    s.start()
    s.prove_template_claims()
    assert s.stop().decision == "advise"


def test_a_calibrated_refutation_blocks(runtime: Runtime, tmp_path: Path) -> None:
    s = ModelSession(runtime, tmp_path, [DECIDE], FakeT2(0.05), calibrated=True)
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "block" and verdict.claim_ids == ["s/d/marks"]
    assert _status(s, "s/d/marks") == "refuted"


def test_a_calibrated_support_settles_the_claim(runtime: Runtime, tmp_path: Path) -> None:
    s = ModelSession(runtime, tmp_path, [DECIDE], FakeT2(0.99), calibrated=True)
    s.start()
    s.prove_template_claims()
    assert s.stop().decision == "allow"
    assert _status(s, "s/d/marks") == "supported"


def test_an_open_deterministic_check_still_blocks(runtime: Runtime, tmp_path: Path) -> None:
    s = ModelSession(runtime, tmp_path, [MISSING, DECIDE], FakeT2(0.5))
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "block" and verdict.claim_ids == ["s/d/marks"]


def _judge(cite: bool = True) -> object:
    """The real Judge over a scripted model that refutes the claim, citing the first
    evidence item in the packet it was shown (or nothing)."""
    import re

    from adr.verify.judge import Judge

    def reply(system: str, prompt: str, schema: dict[str, object]) -> dict[str, object]:
        hashes = re.findall(r'"hash": "([0-9a-f]{64})"', prompt)
        return {
            "choice": "refuted",
            "probability": 0.05,
            "reason": "The diff marks uploads accepted, not completed.",
            "evidence_hashes": hashes[:1] if cite else [],
        }

    return Judge(FakeModel(reply, reply))


JUDGE = (
    "judge",
    {"question": "Does the change mark finished uploads completed?", "evidence": ["request"]},
)


def test_an_advisory_claim_explains_itself_when_the_judge_cites_evidence(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = ModelSession(runtime, tmp_path, [JUDGE])
    s.rt.judge = _judge()  # type: ignore[assignment]
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "advise" and verdict.feedback is not None
    assert "Why, per the judge (advice; it cites" in verdict.feedback
    assert "accepted, not completed" in verdict.feedback


def test_a_calibrated_block_carries_the_diagnosis(runtime: Runtime, tmp_path: Path) -> None:
    s = ModelSession(runtime, tmp_path, [JUDGE], calibrated=True)
    s.rt.judge = _judge()  # type: ignore[assignment]
    s.start()
    s.prove_template_claims()
    verdict = s.stop()
    assert verdict.decision == "block" and verdict.feedback is not None
    lines = verdict.feedback.splitlines()
    assert lines[1].startswith("Gap: T3 says refuted") and lines[2].startswith("Why, per the judge")
    assert lines[3].startswith("Do:")


def test_no_citation_or_no_reason_means_no_diagnosis(runtime: Runtime, tmp_path: Path) -> None:
    s = ModelSession(runtime, tmp_path, [DECIDE], FakeT2(0.1))  # T2: a score, no reason
    s.start()
    s.prove_template_claims()
    assert "Why, per" not in (s.stop().feedback or "")
