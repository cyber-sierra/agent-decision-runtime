from __future__ import annotations

from adr.claims.decompose import required_claims
from adr.core.events import Action, DecisionEvent
from adr.core.session import RunState
from adr.intervene import guardrails
from adr.intervene.compose import compose, summarize
from adr.policy.schema import Guardrails
from adr.policy.store import load_policy

POLICY = load_policy()
LIMITS = Guardrails(max_consecutive_blocks_per_claim=2, max_blocks_per_run=3)


def test_compose_has_one_claim_one_gap_one_check() -> None:
    claim = required_claims(POLICY, "bugfix", "r")[0]
    template = POLICY.policy.required_claims["bugfix"][0]
    text = compose(claim, template, "No test failed first.", ["Fixed.", "Uploads now complete."])
    lines = text.splitlines()
    assert [ln.split(":")[0] for ln in lines] == ["Claim", "Gap", "Do"]
    assert '"Uploads now complete."' in lines[1]  # the more specific sentence is quoted
    assert lines[2] == f"Do: {template.do}"


def test_summarize() -> None:
    assert summarize(2, 2) == "ADR: 2 of 2 required claims supported"
    # The unsupported claims are in the report; the line only points at it.
    assert summarize(2, 2, ".adr/reports/r.md") == "ADR: 2 of 2 required claims supported"
    assert summarize(1, 2, ".adr/reports/r.md") == (
        "ADR: 1 of 2 required claims supported. Details: .adr/reports/r.md"
    )
    # An evidence-backed diagnosis exists nowhere else, so it stays in the line.
    assert summarize(1, 2, ".adr/reports/r.md", [("Uploads complete", "the test asserts 202")]) == (
        "ADR: 1 of 2 required claims supported. Details: .adr/reports/r.md"
        ". Uploads complete: the test asserts 202"
    )


def _event(read_only: bool = False) -> DecisionEvent:
    return DecisionEvent(
        run_id="r",
        harness="claude_code",
        adapter_version="0",
        checkpoint="pre_completion",
        capability="gate",
        deadline_ms=1,
        action=Action(tool="Read", side_effect_class="read_only") if read_only else None,
    )


def _run() -> RunState:
    return RunState(run_id="r", harness="claude_code", adapter_version="0", capability="gate")


def test_blocks_then_downgrades_after_two_consecutive() -> None:
    run, ev = _run(), _event()
    decisions = [
        guardrails.apply("block", "c", ev, run, str(seq), "gate", LIMITS).decision
        for seq in (1, 2, 3)
    ]  # new evidence each time
    assert decisions == ["block", "block", "advise"]


def test_loop_without_new_evidence() -> None:
    run, ev = _run(), _event()
    assert guardrails.apply("block", "c", ev, run, str(5), "gate", LIMITS).decision == "block"
    out = guardrails.apply("block", "c", ev, run, str(5), "gate", LIMITS)
    assert (out.decision, out.hits) == ("allow", ["loop_no_new_evidence:allow_uncertain"])
    run2 = _run()
    guardrails.apply("block", "c", ev, run2, str(5), "ask_human", LIMITS)
    assert (
        guardrails.apply("block", "c", ev, run2, str(5), "ask_human", LIMITS).decision
        == "ask_human"
    )


def test_per_run_cap() -> None:
    run, ev = _run(), _event()
    for i, claim in enumerate(["a", "b", "c"]):
        assert guardrails.apply("block", claim, ev, run, str(i), "gate", LIMITS).decision == "block"
    out = guardrails.apply("block", "d", ev, run, str(9), "gate", LIMITS)
    assert (out.decision, out.hits) == ("advise", ["max_blocks_per_run"])


def test_clear_resets_the_streak() -> None:
    run, ev = _run(), _event()
    guardrails.apply("block", "c", ev, run, str(1), "gate", LIMITS)
    guardrails.apply("block", "c", ev, run, str(2), "gate", LIMITS)
    guardrails.clear(run, "c")
    assert guardrails.apply("block", "c", ev, run, str(3), "gate", LIMITS).decision == "block"


def test_read_only_is_never_blocked_and_allow_passes_through() -> None:
    run = _run()
    out = guardrails.apply("block", "c", _event(read_only=True), run, str(1), "gate", LIMITS)
    assert (out.decision, out.hits) == ("allow", ["read_only_never_blocked"])
    assert guardrails.apply("allow", "c", _event(), run, str(1), "gate", LIMITS).decision == "allow"
    assert run.blocks_total == 0
