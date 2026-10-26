from __future__ import annotations

import pytest
from pydantic import ValidationError

from adr.core.claims import Claim, EvidenceRef
from adr.core.events import Action, ActionResult, DecisionEvent, TaskContext
from adr.core.session import RunState
from adr.core.verdict import CheckSpec, Verdict


def _event(**kw: object) -> DecisionEvent:
    base: dict[str, object] = dict(
        run_id="r1",
        harness="claude_code",
        adapter_version="0",
        checkpoint="pre_action",
        capability="gate",
        deadline_ms=1500,
    )
    return DecisionEvent.model_validate({**base, **kw})


def test_event_round_trip() -> None:
    ev = _event(
        task=TaskContext(request="fix it", workdir="/repo", task_type="bugfix"),
        action=Action(tool="Bash", args={"command": "ls"}, side_effect_class="read_only"),
        result=ActionResult(exit_code=0, output_refs=["abc"], files_changed=["a.py"]),
        agent_message="done",
    )
    assert DecisionEvent.model_validate_json(ev.model_dump_json()) == ev


def test_event_ids_are_unique() -> None:
    assert _event().event_id != _event().event_id


def test_event_rejects_unknown_fields_and_checkpoints() -> None:
    with pytest.raises(ValidationError):
        _event(surprise=1)
    with pytest.raises(ValidationError):
        _event(checkpoint="mid_action")


def test_verdict_round_trip() -> None:
    v = Verdict(
        decision="block",
        feedback="Claim: x\nGap: y\nDo: z",
        record_id="rec",
        required_checks=[CheckSpec(kind="run_named_test", description="run it", command="pytest")],
        claim_ids=["c1"],
    )
    assert Verdict.model_validate_json(v.model_dump_json()) == v


def test_claim_defaults_and_round_trip() -> None:
    c = Claim(
        id="c1",
        run_id="r1",
        text="Uploads complete",
        kind="outcome",
        source="request",
        required=True,
        risk="high",
        template_key="bugfix/outcome/original_failure",
        evidence=[EvidenceRef(artifact_hash="h", kind="command_output", stance="supports")],
    )
    assert c.status == "open" and c.combine == "all"
    assert Claim.model_validate_json(c.model_dump_json()) == c


def test_run_state_budget() -> None:
    run = RunState(run_id="r", harness="h", adapter_version="0", capability="advise")
    assert not run.budget_exhausted
    run.cost_cap_usd, run.cost_spent_usd = 1.0, 1.0
    assert run.budget_exhausted
